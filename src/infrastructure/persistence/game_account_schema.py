"""账号挂牌、导入原文和观测的增量 SQLite 表。"""

GAME_ACCOUNT_SCHEMA = (
    """
    CREATE TABLE IF NOT EXISTS game_accounts (
        id INTEGER PRIMARY KEY,
        platform TEXT,
        platform_item_id TEXT,
        title TEXT,
        archived_at TEXT,
        UNIQUE (platform, platform_item_id)
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS game_account_inputs (
        id INTEGER PRIMARY KEY,
        input_method TEXT NOT NULL CHECK (input_method IN ('manual', 'csv', 'json')),
        received_at TEXT NOT NULL,
        raw_content BLOB NOT NULL
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS game_account_observations (
        id INTEGER PRIMARY KEY,
        account_id INTEGER NOT NULL REFERENCES game_accounts(id),
        input_id INTEGER NOT NULL REFERENCES game_account_inputs(id),
        input_row INTEGER NOT NULL CHECK (input_row > 0),
        payload_json TEXT NOT NULL,
        UNIQUE (input_id, input_row)
    )
    """,
    """
    CREATE INDEX IF NOT EXISTS idx_game_account_observations_latest
    ON game_account_observations(account_id, id DESC)
    """,
)


PANZHI_EXTENSION_RECEIPTS_SCHEMA = """
CREATE TABLE IF NOT EXISTS panzhi_extension_receipts (
    submission_id TEXT PRIMARY KEY NOT NULL,
    content_hash TEXT NOT NULL,
    observation_id INTEGER NOT NULL UNIQUE REFERENCES game_account_observations(id),
    stage TEXT NOT NULL CHECK (stage IN ('list', 'detail')),
    captured_at TEXT NOT NULL,
    observed_payload_json TEXT NOT NULL
)
"""
