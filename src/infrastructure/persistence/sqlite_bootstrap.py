"""
SQLite 启动初始化与旧文件迁移。
"""
from __future__ import annotations

import hashlib
import json
import threading
from pathlib import Path

from src.domain.models.task import legacy_task_payload
from src.infrastructure.persistence.account_notification_schema import ACCOUNT_NOTIFICATION_SCHEMA
from src.infrastructure.persistence.game_account_schema import GAME_ACCOUNT_SCHEMA, PANZHI_EXTENSION_RECEIPTS_SCHEMA
from src.infrastructure.persistence.monitoring_plan_schema import MONITORING_PLAN_SCHEMA
from src.infrastructure.persistence.panzhi_premium_skins_migration import restore_panzhi_premium_skins
from src.infrastructure.persistence.sqlite_connection import (
    TASK_ID_SEQUENCE_KEY,
    TASKS_SCHEMA,
    init_schema,
    sqlite_connection,
)
from src.infrastructure.persistence.storage_names import (
    build_result_filename,
    normalize_keyword_from_filename,
    normalize_keyword_slug,
)


BOOTSTRAP_LOCK = threading.Lock()
LEGACY_CONFIG_FILE = "config.json"
LEGACY_RESULT_DIR = "jsonl"
LEGACY_PRICE_HISTORY_DIR = "price_history"
TASKS_BOOTSTRAP_KEY = "bootstrap:legacy_tasks"
RESULTS_BOOTSTRAP_KEY = "bootstrap:legacy_results"
SNAPSHOTS_BOOTSTRAP_KEY = "bootstrap:legacy_price_snapshots"
TASK_SCHEMA_MIGRATION_KEY = "migration:keyword_tasks"
GAME_ACCOUNT_MIGRATION_KEY = "migration:game_account_rules_v1"
PANZHI_EXTENSION_MIGRATION_KEY = "migration:panzhi_extension_receipts_v1"
ACCOUNT_NOTIFICATION_MIGRATION_KEY = "migration:account_notifications_v1"
BARK_TEST_MIGRATION_KEY = "migration:bark_push_tests_v1"
MATCH_LOOKUP_KEY = "migration:current_plan_match_index_v1"
PREFERRED_SKINS_MIGRATION_KEY = "migration:plan_preferred_skins_v1"
PANZHI_PREMIUM_SKINS_KEY = "migration:panzhi_premium_skins_v1"
TASK_COLUMNS = (
    "id", "task_name", "enabled", "keyword", "description", "max_pages",
    "personal_only", "min_price", "max_price", "cron", "account_state_file",
    "account_strategy", "free_shipping", "new_publish_option", "region",
    "keyword_rules_json", "is_running",
)
TASK_CONFIG_COLUMNS = tuple(
    column for column in TASK_COLUMNS if column not in {"id", "is_running"}
)


def insert_task_row(conn, values: dict, *, table: str = "tasks") -> None:
    columns = ", ".join(TASK_COLUMNS)
    parameters = ", ".join(f":{column}" for column in TASK_COLUMNS)
    conn.execute(f"INSERT INTO {table} ({columns}) VALUES ({parameters})", values)


def bootstrap_sqlite_storage(
    db_path: str | None = None,
    *,
    legacy_config_file: str | None = LEGACY_CONFIG_FILE,
    legacy_result_dir: str = LEGACY_RESULT_DIR,
    legacy_price_history_dir: str = LEGACY_PRICE_HISTORY_DIR,
) -> None:
    with BOOTSTRAP_LOCK:
        with sqlite_connection(db_path) as conn, conn:
            if _is_bootstrapped(conn):
                return
            conn.execute("BEGIN IMMEDIATE")
            init_schema(conn)
            _migrate_task_schema(conn)
            _import_tasks_if_needed(conn, legacy_config_file)
            _import_results_if_needed(conn, legacy_result_dir)
            _import_price_snapshots_if_needed(conn, legacy_price_history_dir)
            _migrate_game_accounts(conn)
            _migrate_preferred_skins(conn)
            if not _bootstrap_completed(conn, MATCH_LOOKUP_KEY):
                conn.execute("CREATE INDEX IF NOT EXISTS idx_plan_observation_match "
                             "ON monitoring_plan_matches(plan_id, version, account_id, observation_id, id DESC)")
                _mark_bootstrap_completed(conn, MATCH_LOOKUP_KEY)
            _migrate_account_notifications(conn)
            _migrate_bark_push_tests(conn)
            if not _bootstrap_completed(conn, PANZHI_EXTENSION_MIGRATION_KEY):
                conn.execute(PANZHI_EXTENSION_RECEIPTS_SCHEMA)
                _mark_bootstrap_completed(conn, PANZHI_EXTENSION_MIGRATION_KEY)
            if not _bootstrap_completed(conn, PANZHI_PREMIUM_SKINS_KEY):
                restore_panzhi_premium_skins(conn)
                _mark_bootstrap_completed(conn, PANZHI_PREMIUM_SKINS_KEY)
            conn.execute(
                """
                INSERT OR IGNORE INTO app_metadata(key, value)
                SELECT ?, COALESCE(MAX(id), -1) FROM tasks
                """,
                (TASK_ID_SEQUENCE_KEY,),
            )


def _is_bootstrapped(conn) -> bool:
    # Avoid taking a write lock on every read after initial setup.
    if conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'app_metadata'"
    ).fetchone() is None:
        return False
    return all(_bootstrap_completed(conn, key) for key in (
        TASK_SCHEMA_MIGRATION_KEY,
        TASK_ID_SEQUENCE_KEY,
        TASKS_BOOTSTRAP_KEY,
        RESULTS_BOOTSTRAP_KEY,
        SNAPSHOTS_BOOTSTRAP_KEY,
        GAME_ACCOUNT_MIGRATION_KEY,
        PANZHI_EXTENSION_MIGRATION_KEY,
        PANZHI_PREMIUM_SKINS_KEY,
        ACCOUNT_NOTIFICATION_MIGRATION_KEY,
        BARK_TEST_MIGRATION_KEY,
        PREFERRED_SKINS_MIGRATION_KEY,
        MATCH_LOOKUP_KEY,
    ))


def _migrate_game_accounts(conn) -> None:
    if _bootstrap_completed(conn, GAME_ACCOUNT_MIGRATION_KEY):
        return
    for statement in (*GAME_ACCOUNT_SCHEMA, *MONITORING_PLAN_SCHEMA):
        conn.execute(statement)
    _mark_bootstrap_completed(conn, GAME_ACCOUNT_MIGRATION_KEY)


def _migrate_preferred_skins(conn) -> None:
    if not _bootstrap_completed(conn, PREFERRED_SKINS_MIGRATION_KEY):
        conn.execute("ALTER TABLE monitoring_plan_versions ADD COLUMN preferred_skins_json TEXT NOT NULL DEFAULT '[]'")
        _mark_bootstrap_completed(conn, PREFERRED_SKINS_MIGRATION_KEY)


def _migrate_account_notifications(conn) -> None:
    if _bootstrap_completed(conn, ACCOUNT_NOTIFICATION_MIGRATION_KEY):
        return
    for statement in ACCOUNT_NOTIFICATION_SCHEMA:
        conn.execute(statement)
    _mark_bootstrap_completed(conn, ACCOUNT_NOTIFICATION_MIGRATION_KEY)


def _migrate_bark_push_tests(conn) -> None:
    if _bootstrap_completed(conn, BARK_TEST_MIGRATION_KEY):
        return
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS bark_push_tests (
            id INTEGER PRIMARY KEY,
            tested_at TEXT NOT NULL,
            outcome TEXT NOT NULL CHECK (
                outcome IN ('accepted', 'http_error', 'timeout', 'failed', 'rejected', 'invalid_response')
            ),
            http_status INTEGER CHECK (
                (outcome = 'http_error' AND http_status IS NOT NULL AND http_status BETWEEN 300 AND 599)
                OR (outcome <> 'http_error' AND http_status IS NULL)
            )
        )
        """
    )
    _mark_bootstrap_completed(conn, BARK_TEST_MIGRATION_KEY)


def _migrate_task_schema(conn) -> None:
    if _bootstrap_completed(conn, TASK_SCHEMA_MIGRATION_KEY):
        return
    columns = {row["name"] for row in conn.execute("PRAGMA table_info(tasks)")}
    if "decision_mode" in columns:
        conn.execute(TASKS_SCHEMA.format(table="tasks_keyword_migration"))
        for row in conn.execute("SELECT * FROM tasks"):
            values = dict(row)
            conn.execute(
                "INSERT INTO app_metadata(key, value) VALUES (?, ?)",
                (f"archive:task_before_keyword_migration:{row['id']}",
                 json.dumps(values, ensure_ascii=False)),
            )
            try:
                values["keyword_rules"] = json.loads(values["keyword_rules_json"] or "[]")
            except json.JSONDecodeError:
                values["keyword_rules"] = []
            values = legacy_task_payload(values)
            values["keyword_rules_json"] = json.dumps(values.get("keyword_rules", []), ensure_ascii=False)
            values["is_running"] = 0
            insert_task_row(conn, values, table="tasks_keyword_migration")
        conn.execute("DROP TABLE tasks")
        conn.execute("ALTER TABLE tasks_keyword_migration RENAME TO tasks")
        conn.execute("CREATE INDEX idx_tasks_name ON tasks(task_name)")
    _mark_bootstrap_completed(conn, TASK_SCHEMA_MIGRATION_KEY)


def _table_is_empty(conn, table_name: str) -> bool:
    row = conn.execute(f"SELECT COUNT(1) AS total FROM {table_name}").fetchone()
    return row is None or int(row["total"]) == 0


def _load_json_file(path: Path):
    if not path.is_file():
        return None
    content = path.read_text(encoding="utf-8").strip()
    if not content:
        return None
    return json.loads(content)


def _import_tasks_if_needed(conn, legacy_config_file: str | None) -> None:
    if _bootstrap_completed(conn, TASKS_BOOTSTRAP_KEY):
        return
    if not _table_is_empty(conn, "tasks"):
        _mark_bootstrap_completed(conn, TASKS_BOOTSTRAP_KEY)
        return
    if legacy_config_file is None:
        _mark_bootstrap_completed(conn, TASKS_BOOTSTRAP_KEY)
        return
    path = Path(legacy_config_file)
    tasks = _load_json_file(path)
    if not isinstance(tasks, list):
        _mark_bootstrap_completed(conn, TASKS_BOOTSTRAP_KEY)
        return

    for index, raw_task in enumerate(tasks):
        if not isinstance(raw_task, dict):
            continue
        task = legacy_task_payload(raw_task)
        insert_task_row(conn, {
            "id": index,
            "task_name": task.get("task_name", ""),
            "enabled": _as_int(task.get("enabled", True)),
            "keyword": task.get("keyword", ""),
            "description": task.get("description", ""),
            "max_pages": int(task.get("max_pages", 1) or 1),
            "personal_only": _as_int(task.get("personal_only", False)),
            "min_price": task.get("min_price"),
            "max_price": task.get("max_price"),
            "cron": task.get("cron"),
            "account_state_file": task.get("account_state_file"),
            "account_strategy": task.get("account_strategy") or "auto",
            "free_shipping": _as_int(task.get("free_shipping", True)),
            "new_publish_option": task.get("new_publish_option"),
            "region": task.get("region"),
            "keyword_rules_json": json.dumps(task.get("keyword_rules", []), ensure_ascii=False),
            "is_running": 0,
        })
    _mark_bootstrap_completed(conn, TASKS_BOOTSTRAP_KEY)


def _import_results_if_needed(conn, legacy_result_dir: str) -> None:
    if _bootstrap_completed(conn, RESULTS_BOOTSTRAP_KEY):
        return
    if not _table_is_empty(conn, "result_items"):
        _mark_bootstrap_completed(conn, RESULTS_BOOTSTRAP_KEY)
        return
    result_dir = Path(legacy_result_dir)
    if not result_dir.exists():
        _mark_bootstrap_completed(conn, RESULTS_BOOTSTRAP_KEY)
        return

    for path in sorted(result_dir.glob("*.jsonl")):
        filename = path.name
        keyword = normalize_keyword_from_filename(filename)
        with path.open("r", encoding="utf-8") as handle:
            for line in handle:
                text = line.strip()
                if not text:
                    continue
                try:
                    record = json.loads(text)
                except json.JSONDecodeError:
                    continue
                _insert_result_record(conn, record, keyword=keyword, filename=filename)
    _mark_bootstrap_completed(conn, RESULTS_BOOTSTRAP_KEY)


def _import_price_snapshots_if_needed(conn, legacy_price_history_dir: str) -> None:
    if _bootstrap_completed(conn, SNAPSHOTS_BOOTSTRAP_KEY):
        return
    if not _table_is_empty(conn, "price_snapshots"):
        _mark_bootstrap_completed(conn, SNAPSHOTS_BOOTSTRAP_KEY)
        return
    history_dir = Path(legacy_price_history_dir)
    if not history_dir.exists():
        _mark_bootstrap_completed(conn, SNAPSHOTS_BOOTSTRAP_KEY)
        return

    for path in sorted(history_dir.glob("*_history.jsonl")):
        with path.open("r", encoding="utf-8") as handle:
            for line in handle:
                text = line.strip()
                if not text:
                    continue
                try:
                    record = json.loads(text)
                except json.JSONDecodeError:
                    continue
                _insert_price_snapshot(conn, record)
    _mark_bootstrap_completed(conn, SNAPSHOTS_BOOTSTRAP_KEY)


def _insert_result_record(conn, record: dict, *, keyword: str, filename: str) -> None:
    item = record.get("商品信息", {}) or {}
    analysis = record.get("ai_analysis", {}) or {}
    link = str(item.get("商品链接") or "")
    if link:
        link_unique_key = link.split("&", 1)[0]
    else:
        item_id = str(item.get("商品ID") or "").strip()
        if item_id:
            link_unique_key = f"item:{item_id}"
        else:
            link_unique_key = "hash:" + hashlib.sha1(
                json.dumps(record, ensure_ascii=False, sort_keys=True).encode("utf-8")
            ).hexdigest()
    final_keyword = str(record.get("搜索关键字") or keyword)
    result_filename = filename or build_result_filename(final_keyword)
    keyword_hit_count = analysis.get("keyword_hit_count", 0)
    try:
        keyword_hit_count = int(keyword_hit_count)
    except (TypeError, ValueError):
        keyword_hit_count = 0

    conn.execute(
        """
        INSERT OR IGNORE INTO result_items (
            result_filename, keyword, task_name, crawl_time, publish_time, price,
            price_display, item_id, title, link, link_unique_key, seller_nickname,
            is_recommended, analysis_source, keyword_hit_count, raw_json
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            result_filename,
            final_keyword,
            record.get("任务名称", ""),
            record.get("爬取时间", ""),
            item.get("发布时间"),
            _parse_price(item.get("当前售价")),
            item.get("当前售价"),
            item.get("商品ID"),
            item.get("商品标题"),
            link,
            link_unique_key,
            (record.get("卖家信息", {}) or {}).get("卖家昵称") or item.get("卖家昵称"),
            _as_int(analysis.get("is_recommended", False)),
            analysis.get("analysis_source"),
            keyword_hit_count,
            json.dumps(record, ensure_ascii=False),
        ),
    )


def _insert_price_snapshot(conn, record: dict) -> None:
    keyword = str(record.get("keyword") or "")
    slug = str(record.get("keyword_slug") or normalize_keyword_slug(keyword))
    conn.execute(
        """
        INSERT OR IGNORE INTO price_snapshots (
            keyword_slug, keyword, task_name, snapshot_time, snapshot_day, run_id,
            item_id, title, price, price_display, tags_json, region, seller,
            publish_time, link
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            slug,
            keyword,
            record.get("task_name", ""),
            record.get("snapshot_time", ""),
            record.get("snapshot_day", ""),
            record.get("run_id", ""),
            record.get("item_id", ""),
            record.get("title", ""),
            _parse_price(record.get("price")),
            record.get("price_display"),
            json.dumps(record.get("tags") or [], ensure_ascii=False),
            record.get("region"),
            record.get("seller"),
            record.get("publish_time"),
            record.get("link"),
        ),
    )


def _as_int(value) -> int:
    if isinstance(value, bool):
        return 1 if value else 0
    if value is None:
        return 0
    return 1 if str(value).strip().lower() in {"1", "true", "yes", "on"} else 0


def _parse_price(value):
    if value is None:
        return None
    if isinstance(value, (int, float)):
        return round(float(value), 2)

    text = str(value).strip().replace("¥", "").replace(",", "")
    if not text or text in {"价格异常", "暂无", "-", "N/A"}:
        return None
    if text.endswith("万"):
        text = str(float(text[:-1]) * 10000)
    try:
        return round(float(text), 2)
    except (TypeError, ValueError):
        return None


def _bootstrap_completed(conn, key: str) -> bool:
    row = conn.execute(
        "SELECT value FROM app_metadata WHERE key = ?",
        (key,),
    ).fetchone()
    return row is not None


def _mark_bootstrap_completed(conn, key: str) -> None:
    conn.execute(
        """
        INSERT OR REPLACE INTO app_metadata(key, value)
        VALUES (?, 'done')
        """,
        (key,),
    )
