"""王者荣耀挂牌及原始观测的 SQLite 仓储。"""

import json
import sqlite3
from collections.abc import Callable, Iterator, Sequence
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Literal

from src.domain.models.game_account import (
    PLATFORM_ALIASES, MANAGED_ACCOUNT_PLATFORMS,
    AccountObservation,
    GameAccount,
    GameAccountPayload,
    InputMethod,
)
from src.domain.skin_catalog import skin_names, skin_quality
from src.infrastructure.persistence.sqlite_bootstrap import bootstrap_sqlite_storage
from src.infrastructure.persistence.sqlite_connection import sqlite_connection


AccountObservationsSaved = Callable[[sqlite3.Connection, int, Sequence[GameAccount]], None]
AccountObservationUnchanged = Callable[[sqlite3.Connection, GameAccount], None]
AccountObservationMerge = Callable[[GameAccount, GameAccountPayload], GameAccountPayload]


LATEST_ACCOUNT = """
SELECT account.id, observation.id AS observation_id, input.input_method, observation.payload_json,
       (SELECT first_input.received_at FROM game_account_observations first_obs
        JOIN game_account_inputs first_input ON first_input.id = first_obs.input_id
        WHERE first_obs.account_id = account.id ORDER BY first_obs.id LIMIT 1) AS first_seen_at
FROM game_accounts AS account
JOIN game_account_observations AS observation ON observation.id = (
    SELECT latest.id FROM game_account_observations AS latest
    WHERE latest.account_id = account.id
    ORDER BY latest.id DESC LIMIT 1
)
JOIN game_account_inputs AS input ON input.id = observation.input_id
"""

# The edit form does not submit these import fields.
_RETAINED_IMPORT_FIELDS = {
    "premium_wushuang_count", "premium_legendary_count", "star_legendary_count",
    "image_urls", "shipping_region", "published_at_text", "display_code",
    "field_sources", "field_conflicts",
}


class DuplicateAccountIdentity(ValueError):
    """编辑后的平台标识已归另一个挂牌使用。"""


class PanzhiSubmissionConflict(ValueError):
    """同一个扩展提交编号已用于另一条观测。"""


@dataclass(frozen=True)
class PanzhiObservationReceipt:
    account_id: int
    observation_id: int
    duplicate: bool = False


def _to_account(row: sqlite3.Row) -> GameAccount:
    return GameAccount.model_validate({
        **json.loads(row["payload_json"]),
        "id": row["id"],
        "observation_id": row["observation_id"],
        "input_method": row["input_method"],
        "first_seen_at": row["first_seen_at"] if "first_seen_at" in row.keys() else None,
    })


def _read_account(conn: sqlite3.Connection, account_id: int) -> GameAccount | None:
    row = conn.execute(
        f"{LATEST_ACCOUNT} WHERE account.archived_at IS NULL AND account.id = ?",
        (account_id,),
    ).fetchone()
    return _to_account(row) if row is not None else None


def get_account(
    account_id: int, *, conn: sqlite3.Connection | None = None
) -> GameAccount | None:
    if conn is not None:
        return _read_account(conn, account_id)
    bootstrap_sqlite_storage()
    with sqlite_connection() as owned_conn:
        return _read_account(owned_conn, account_id)


def get_account_before_import(
    conn: sqlite3.Connection, account: GameAccount, input_id: int,
) -> GameAccount | None:
    """Read the preceding observation from outside the current input batch."""
    row = conn.execute(
        """
        SELECT observation.account_id AS id, observation.id AS observation_id,
               input.input_method, observation.payload_json
        FROM game_account_observations AS observation
        JOIN game_account_inputs AS input ON input.id = observation.input_id
        WHERE observation.account_id = ? AND observation.id < ? AND observation.input_id <> ?
        ORDER BY observation.id DESC LIMIT 1
        """,
        (account.id, account.observation_id, input_id),
    ).fetchone()
    if row is None:
        return None
    previous = _to_account(row)
    if (previous.platform, previous.platform_item_id) != (account.platform, account.platform_item_id):
        return None
    return previous


def iter_accounts(
    *, conn: sqlite3.Connection, offset: int = 0, limit: int | None = None
) -> Iterator[GameAccount]:
    """在调用方的事务内按挂牌 ID 读取活动观测。"""
    rows = conn.execute(
        f"""
        {LATEST_ACCOUNT}
        WHERE account.archived_at IS NULL
        ORDER BY account.id
        LIMIT ? OFFSET ?
        """,
        (-1 if limit is None else limit, offset),
    )
    for row in rows:
        yield _to_account(row)


def list_skin_catalog() -> list[dict]:
    """Collect distinct names from the latest observation of each active managed listing."""
    bootstrap_sqlite_storage()
    with sqlite_connection() as conn:
        rows = conn.execute(f"""
            WITH latest AS ({LATEST_ACCOUNT}
                WHERE account.archived_at IS NULL AND account.platform IN (?, ?))
            SELECT DISTINCT json_extract(skin.value, '$.name') AS name,
                   json_extract(skin.value, '$.quality') AS quality,
                   json_extract(latest.payload_json, '$.source') AS source
            FROM latest, json_each(latest.payload_json, '$.skins') AS skin
            WHERE skin.type = 'object'
        """, MANAGED_ACCOUNT_PLATFORMS)
        groups: dict[str | None, set[str]] = {}
        for row in rows:
            names = skin_names(row["name"], row["source"])
            if names:
                groups.setdefault(skin_quality(row["quality"]), set()).update(names)
    return [{"quality": quality, "names": sorted(names)} for quality, names in groups.items()]


def count_accounts(*, conn: sqlite3.Connection) -> int:
    return conn.execute(
        "SELECT count(*) FROM game_accounts WHERE archived_at IS NULL"
    ).fetchone()[0]


def list_accounts(
    offset: int = 0,
    limit: int = 100,
    q: str | None = None,
    *,
    platforms: tuple[str, ...] = (),
    matches: Callable[[GameAccount], bool] | None = None,
) -> tuple[list[GameAccount], int]:
    bootstrap_sqlite_storage()
    where = "WHERE account.archived_at IS NULL"
    params = ()
    if q and (query := q.strip()):
        where += """
            AND (
                instr(lower(coalesce(account.title, '')), lower(?)) > 0
                OR instr(lower(coalesce(account.platform_item_id, '')), lower(?)) > 0
                OR instr(lower(coalesce(account.platform, '')), lower(?)) > 0
                OR account.platform = ?
            )
        """
        params = (query, query, query, PLATFORM_ALIASES.get(query))
    if platforms:
        placeholders = ", ".join("?" for _ in platforms)
        where += f" AND account.platform IN ({placeholders})"
        params = (*params, *platforms)

    with sqlite_connection() as conn, conn:
        conn.execute("BEGIN")
        if matches is not None:
            rows = conn.execute(f"{LATEST_ACCOUNT} {where} ORDER BY account.id DESC", params)
            total = 0
            accounts = []
            for row in rows:
                account = _to_account(row)
                if matches(account):
                    if offset <= total < offset + limit:
                        accounts.append(account)
                    total += 1
            return accounts, total
        total = conn.execute(
            f"SELECT count(*) FROM game_accounts AS account {where}", params
        ).fetchone()[0]
        rows = conn.execute(
            f"{LATEST_ACCOUNT} {where} ORDER BY account.id DESC LIMIT ? OFFSET ?",
            (*params, limit, offset),
        )
        return [_to_account(row) for row in rows], total


def _record_input(conn: sqlite3.Connection, method: InputMethod, raw_content: bytes) -> int:
    cursor = conn.execute(
        """
        INSERT INTO game_account_inputs (input_method, received_at, raw_content)
        VALUES (?, ?, ?)
        """,
        (method, datetime.now(timezone.utc).isoformat(), raw_content),
    )
    return cursor.lastrowid


def _record_observation(
    conn: sqlite3.Connection,
    account_id: int,
    input_id: int,
    row: int,
    payload: GameAccountPayload,
) -> int:
    cursor = conn.execute(
        """
        INSERT INTO game_account_observations (account_id, input_id, input_row, payload_json)
        VALUES (?, ?, ?, ?)
        """,
        (account_id, input_id, row, payload.model_dump_json()),
    )
    return cursor.lastrowid


def _upsert_identity(conn: sqlite3.Connection, payload: GameAccountPayload) -> int:
    row = conn.execute(
        """
        INSERT INTO game_accounts (platform, platform_item_id, title)
        VALUES (?, ?, ?)
        ON CONFLICT (platform, platform_item_id) DO UPDATE SET
            title = excluded.title, archived_at = NULL
        RETURNING id
        """,
        (payload.platform, payload.platform_item_id, payload.title),
    ).fetchone()
    return row["id"]


def _preserve_import_fields(
    payload: GameAccountPayload, previous: GameAccount, omitted_fields: set[str],
) -> GameAccountPayload:
    values = {name: getattr(previous, name) for name in omitted_fields}
    if payload.published_at != previous.published_at:
        values.pop("published_at_text", None)
    # A manual edit supersedes the import evidence for the changed field.
    for metadata_field in ("field_sources", "field_conflicts"):
        evidence = values.get(metadata_field)
        if evidence is not None:
            values[metadata_field] = {
                name: detail for name, detail in evidence.items()
                if name in GameAccountPayload.model_fields
                and getattr(previous, name) == values.get(name, getattr(payload, name))
            } or None
    return payload.model_copy(update=values)


def save_account(
    payload: GameAccountPayload,
    raw_content: bytes,
    *,
    account_id: int | None = None,
    on_saved: AccountObservationsSaved | None = None,
) -> GameAccount | None:
    bootstrap_sqlite_storage()
    with sqlite_connection() as conn, conn:
        conn.execute("BEGIN IMMEDIATE")
        if account_id is None:
            account_id = _upsert_identity(conn, payload)
        else:
            omitted_fields = _RETAINED_IMPORT_FIELDS - payload.model_fields_set
            if omitted_fields:
                previous = _read_account(conn, account_id)
                if previous is None:
                    return None
                if (previous.platform, previous.platform_item_id) == (payload.platform, payload.platform_item_id):
                    payload = _preserve_import_fields(payload, previous, omitted_fields)
            try:
                changed = conn.execute(
                    """
                    UPDATE game_accounts SET platform = ?, platform_item_id = ?, title = ?
                    WHERE id = ? AND archived_at IS NULL
                    """,
                    (payload.platform, payload.platform_item_id, payload.title, account_id),
                ).rowcount
            except sqlite3.IntegrityError as exc:
                raise DuplicateAccountIdentity("这个平台商品 ID 已由另一条记录使用。") from exc
            if not changed:
                return None

        input_id = _record_input(conn, "manual", raw_content)
        observation_id = _record_observation(conn, account_id, input_id, 1, payload)
        account = GameAccount(
            **payload.model_dump(),
            id=account_id,
            observation_id=observation_id,
            input_method="manual",
        )
        if on_saved is not None:
            on_saved(conn, input_id, [account])
        return account


def save_imported_accounts(
    method: InputMethod,
    raw_content: bytes,
    records: Sequence[tuple[int, GameAccountPayload]],
    *,
    on_saved: AccountObservationsSaved | None = None,
    merge_existing: AccountObservationMerge | None = None,
) -> int:
    if not records:
        return 0
    bootstrap_sqlite_storage()
    with sqlite_connection() as conn, conn:
        conn.execute("BEGIN IMMEDIATE")
        input_id = _record_input(conn, method, raw_content)
        final_records: dict[int, tuple[int, GameAccountPayload]] = {}
        for row, payload in records:
            if merge_existing is not None:
                latest = conn.execute(
                    f"{LATEST_ACCOUNT} WHERE account.platform = ? AND account.platform_item_id = ? "
                    "AND account.archived_at IS NULL",
                    (payload.platform, payload.platform_item_id),
                ).fetchone()
                if latest is not None:
                    payload = merge_existing(_to_account(latest), payload)
            account_id = _upsert_identity(conn, payload)
            observation_id = _record_observation(conn, account_id, input_id, row, payload)
            if on_saved is not None:
                final_records[account_id] = (observation_id, payload)
        if on_saved is not None:
            on_saved(conn, input_id, [
                GameAccount(**payload.model_dump(), id=account_id, observation_id=observation_id, input_method=method)
                for account_id, (observation_id, payload) in final_records.items()
            ])
    return len(records)


def save_collected_account(
    conn, record: dict, payload: GameAccountPayload, *,
    on_saved: AccountObservationsSaved, on_unchanged: AccountObservationUnchanged | None = None,
) -> str:
    """Merge observed fields and save a changed listing within the collector's transaction."""
    existing = conn.execute(
        "SELECT id, archived_at FROM game_accounts WHERE platform = ? AND platform_item_id = ?",
        (payload.platform, payload.platform_item_id),
    ).fetchone()
    if existing:
        if existing["archived_at"] is not None:
            return "skipped"
        previous = _read_account(conn, existing["id"])
        previous_values = previous.model_dump(include=set(GameAccountPayload.model_fields))
        observed = payload.model_dump(exclude_none=True)
        merged = GameAccountPayload.model_validate({**previous_values, **observed})
        if merged == GameAccountPayload.model_validate(previous_values):
            if on_unchanged is not None:
                on_unchanged(conn, previous)
            return "unchanged"
        payload = merged

    account_id = _upsert_identity(conn, payload)
    raw = json.dumps(record, ensure_ascii=False).encode("utf-8")
    input_id = _record_input(conn, "json", raw)
    observation_id = _record_observation(conn, account_id, input_id, 1, payload)
    account = GameAccount(**payload.model_dump(), id=account_id, observation_id=observation_id, input_method="json")
    on_saved(conn, input_id, [account])
    return "updated" if existing else "added"


def save_panzhi_extension_observation(
    payload: GameAccountPayload,
    raw_content: bytes,
    *,
    submission_id: str,
    content_hash: str,
    stage: Literal["list", "detail"],
    captured_at: str,
    db_path: str,
    merge_existing: AccountObservationMerge,
    on_saved: AccountObservationsSaved,
) -> PanzhiObservationReceipt:
    """Append one measured observation alongside its effective listing snapshot."""
    bootstrap_sqlite_storage(db_path)
    with sqlite_connection(db_path) as conn, conn:
        conn.execute("BEGIN IMMEDIATE")
        receipt = conn.execute(
            """
            SELECT receipt.content_hash, receipt.observation_id, observation.account_id
            FROM panzhi_extension_receipts AS receipt
            JOIN game_account_observations AS observation ON observation.id = receipt.observation_id
            WHERE receipt.submission_id = ?
            """,
            (submission_id,),
        ).fetchone()
        if receipt is not None:
            if receipt["content_hash"] != content_hash:
                raise PanzhiSubmissionConflict("提交编号已用于不同的观测。")
            return PanzhiObservationReceipt(receipt["account_id"], receipt["observation_id"], duplicate=True)

        existing = conn.execute(
            "SELECT id, archived_at FROM game_accounts WHERE platform = ? AND platform_item_id = ?",
            (payload.platform, payload.platform_item_id),
        ).fetchone()
        effective = payload
        if existing is None:
            account_id = _upsert_identity(conn, payload)
        else:
            account_id = existing["id"]
            previous_row = conn.execute(f"{LATEST_ACCOUNT} WHERE account.id = ?", (account_id,)).fetchone()
            if previous_row is not None:
                previous = _to_account(previous_row)
                newest_capture = conn.execute(
                    """
                    SELECT MAX(receipt.captured_at)
                    FROM game_account_observations AS observation
                    JOIN panzhi_extension_receipts AS receipt ON receipt.observation_id = observation.id
                    WHERE observation.account_id = ?
                    """,
                    (account_id,),
                ).fetchone()[0]
                if newest_capture is not None and captured_at < newest_capture:
                    effective = GameAccountPayload.model_validate(previous.model_dump(include=set(GameAccountPayload.model_fields)))
                else:
                    effective = merge_existing(previous, payload)
            conn.execute("UPDATE game_accounts SET title = ? WHERE id = ?", (effective.title, account_id))

        input_id = _record_input(conn, "json", raw_content)
        observation_id = _record_observation(conn, account_id, input_id, 1, effective)
        conn.execute(
            """
            INSERT INTO panzhi_extension_receipts
                (submission_id, content_hash, observation_id, stage, captured_at, observed_payload_json)
            VALUES (?, ?, ?, ?, ?, ?)
            """,
            (submission_id, content_hash, observation_id, stage, captured_at, payload.model_dump_json()),
        )
        if existing is None or existing["archived_at"] is None:
            account = GameAccount(
                **effective.model_dump(), id=account_id, observation_id=observation_id, input_method="json",
            )
            on_saved(conn, input_id, [account])
        return PanzhiObservationReceipt(account_id, observation_id)


def archive_account(account_id: int) -> bool:
    bootstrap_sqlite_storage()
    with sqlite_connection() as conn, conn:
        return conn.execute(
            "UPDATE game_accounts SET archived_at = ? WHERE id = ? AND archived_at IS NULL",
            (datetime.now(timezone.utc).isoformat(), account_id),
        ).rowcount == 1


_OBSERVATION_COLUMNS = """observation.id AS observation_id, observation.input_row,
                          COALESCE(receipt.observed_payload_json, observation.payload_json) AS payload_json,
                          input.input_method, input.received_at, receipt.captured_at, receipt.stage AS capture_stage"""
_OBSERVATION_TABLES = """
FROM game_account_observations AS observation
JOIN game_account_inputs AS input ON input.id = observation.input_id
LEFT JOIN panzhi_extension_receipts AS receipt ON receipt.observation_id = observation.id
"""


def _to_observation(row: sqlite3.Row, payload: dict) -> AccountObservation:
    return AccountObservation(
        observation_id=row["observation_id"], input_method=row["input_method"],
        input_row=row["input_row"], received_at=row["received_at"],
        price=payload.get("price"), url=payload.get("url"),
        status=payload.get("status"), source=payload.get("source"),
        captured_at=row["captured_at"], capture_stage=row["capture_stage"],
    )


def list_account_observations(
    account_id: int, offset: int, limit: int,
) -> tuple[list[AccountObservation], int] | None:
    bootstrap_sqlite_storage()
    with sqlite_connection() as conn, conn:
        conn.execute("BEGIN")
        if conn.execute("SELECT 1 FROM game_accounts WHERE id = ?", (account_id,)).fetchone() is None:
            return None
        total = conn.execute(
            "SELECT count(*) FROM game_account_observations WHERE account_id = ?", (account_id,),
        ).fetchone()[0]
        rows = conn.execute(
            f"""SELECT {_OBSERVATION_COLUMNS} {_OBSERVATION_TABLES}
                WHERE observation.account_id = ? ORDER BY observation.id DESC LIMIT ? OFFSET ?""",
            (account_id, limit, offset),
        )
        return [_to_observation(row, json.loads(row["payload_json"])) for row in rows], total


def get_account_observation_source(
    account_id: int, observation_id: int,
) -> tuple[AccountObservation, GameAccountPayload, bytes] | None:
    bootstrap_sqlite_storage()
    with sqlite_connection() as conn:
        row = conn.execute(
            f"""
            SELECT {_OBSERVATION_COLUMNS}, input.raw_content {_OBSERVATION_TABLES}
            WHERE observation.account_id = ? AND observation.id = ?
            """,
            (account_id, observation_id),
        ).fetchone()
        if row is None:
            return None
        payload = json.loads(row["payload_json"])
        return _to_observation(row, payload), GameAccountPayload.model_validate(payload), row["raw_content"]
