"""Recover omitted skin groups from existing Panzhi web descriptions."""

import json
import re

from src.domain.models.game_account import Skin
from src.domain.skin_catalog import skin_quality
from src.infrastructure.adapters.panzhi_web import LIVE_SOURCE, PREMIUM_SKIN_FIELDS, skin_group_details


def restore_panzhi_premium_skins(conn):
    # A new derived observation leaves the original input, match history and any
    # notification receipts intact. Candidates evaluate the new observation ID.
    rows = conn.execute("""
        SELECT a.id, o.payload_json, o.input_id, o.input_row
        FROM game_accounts a JOIN game_account_observations o ON o.id = (
            SELECT MAX(id) FROM game_account_observations WHERE account_id = a.id
        )
        JOIN game_account_inputs i ON i.id = o.input_id
        WHERE a.platform = 'panzhi' AND i.input_method = 'json'
          AND json_extract(o.payload_json, '$.source') = ?
          AND instr(json_extract(o.payload_json, '$.description'), '【珍品') > 0
    """, (LIVE_SOURCE,))
    for row in rows:
        payload = json.loads(row["payload_json"])
        groups = {skin_quality(s.get("quality")) for s in payload.get("skins") or []}
        changed = False
        for label, value in re.findall(r"【([^】]+)】\s*([^【]*)", payload["description"]):
            quality = label.removesuffix("皮肤")
            field = PREMIUM_SKIN_FIELDS.get(quality)
            if not field:
                continue
            count, entries = skin_group_details(value)
            if count is None or payload.get(field) not in (None, count):
                continue
            if payload.get(field) is None:
                payload[field] = count
                changed = True
            if entries and quality not in groups and not payload.get("skins_complete"):
                skins = [Skin(name=e["名称"], quality=quality, aliases=e["别名"]).model_dump() for e in entries]
                payload["skins"] = (payload.get("skins") or []) + skins
                groups.add(quality)
                changed = True
        if changed:
            # Preserve the source bytes, row number and time of the original capture.
            new_input = conn.execute("""
                INSERT INTO game_account_inputs(input_method, received_at, raw_content)
                SELECT input_method, received_at, raw_content FROM game_account_inputs WHERE id = ?
            """, (row["input_id"],)).lastrowid
            conn.execute("""
                INSERT INTO game_account_observations(account_id, input_id, input_row, payload_json)
                VALUES (?, ?, ?, ?)
            """, (row["id"], new_input, row["input_row"], json.dumps(payload, ensure_ascii=False)))
