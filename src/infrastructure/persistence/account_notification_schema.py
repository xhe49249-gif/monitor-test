"""SQLite storage for account Bark preferences, events and attempts."""

ACCOUNT_NOTIFICATION_SCHEMA = (
    """
    CREATE TABLE IF NOT EXISTS account_notification_global_settings (
        id INTEGER PRIMARY KEY CHECK(id = 1),
        enabled INTEGER NOT NULL CHECK(enabled IN (0, 1))
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS account_plan_notification_settings (
        plan_id INTEGER PRIMARY KEY REFERENCES monitoring_plans(id),
        enabled INTEGER NOT NULL CHECK(enabled IN (0, 1)),
        notify_first_match INTEGER NOT NULL CHECK(notify_first_match IN (0, 1)),
        notify_price_drop INTEGER NOT NULL CHECK(notify_price_drop IN (0, 1)),
        min_drop_amount TEXT,
        min_drop_percent TEXT,
        target_price TEXT,
        important_fields_json TEXT NOT NULL
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS account_notification_events (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        plan_id INTEGER NOT NULL REFERENCES monitoring_plans(id),
        account_id INTEGER NOT NULL REFERENCES game_accounts(id),
        observation_id INTEGER NOT NULL REFERENCES game_account_observations(id),
        event_type TEXT NOT NULL CHECK(event_type IN ('first_match', 'price_drop', 'important_change')),
        dedupe_key TEXT NOT NULL,
        title TEXT NOT NULL,
        body TEXT NOT NULL,
        url TEXT,
        created_at TEXT NOT NULL,
        status TEXT NOT NULL DEFAULT 'pending' CHECK(status IN ('pending', 'sending', 'sent', 'failed')),
        attempt_count INTEGER NOT NULL DEFAULT 0 CHECK(attempt_count >= 0),
        lease_until TEXT,
        last_error TEXT,
        UNIQUE (plan_id, account_id, event_type, dedupe_key)
    )
    """,
    """
    CREATE INDEX IF NOT EXISTS idx_account_notification_event_status
    ON account_notification_events(status, id)
    """,
    """
    CREATE INDEX IF NOT EXISTS idx_monitoring_plan_matches_account
    ON monitoring_plan_matches(plan_id, account_id) WHERE result = 'match'
    """,
    """
    CREATE TABLE IF NOT EXISTS account_notification_attempts (
        event_id INTEGER NOT NULL REFERENCES account_notification_events(id),
        attempt_number INTEGER NOT NULL CHECK(attempt_number > 0),
        started_at TEXT NOT NULL,
        finished_at TEXT,
        success INTEGER CHECK(success IN (0, 1)),
        message TEXT,
        PRIMARY KEY (event_id, attempt_number)
    )
    """,
)
