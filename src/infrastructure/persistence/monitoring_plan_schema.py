"""SQLite schema for monitoring plans and historical rule evaluation."""

MONITORING_PLAN_SCHEMA = (
    """
    CREATE TABLE IF NOT EXISTS monitoring_plans (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        task_id INTEGER REFERENCES tasks(id) ON DELETE SET NULL,
        name TEXT NOT NULL,
        version INTEGER NOT NULL CHECK(version > 0),
        created_at TEXT NOT NULL,
        updated_at TEXT NOT NULL,
        archived_at TEXT
    )
    """,
    """
    CREATE UNIQUE INDEX IF NOT EXISTS idx_monitoring_plans_active_task
    ON monitoring_plans(task_id)
    WHERE archived_at IS NULL AND task_id IS NOT NULL
    """,
    """
    CREATE TABLE IF NOT EXISTS monitoring_plan_versions (
        plan_id INTEGER NOT NULL REFERENCES monitoring_plans(id),
        version INTEGER NOT NULL CHECK(version > 0),
        unknown_policy TEXT NOT NULL CHECK(unknown_policy IN ('reject', 'accept', 'review')),
        rule_json TEXT NOT NULL,
        created_at TEXT NOT NULL,
        PRIMARY KEY (plan_id, version)
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS monitoring_plan_matches (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        plan_id INTEGER NOT NULL,
        task_id INTEGER,
        version INTEGER NOT NULL,
        account_id INTEGER NOT NULL REFERENCES game_accounts(id),
        account_title TEXT,
        observation_id INTEGER NOT NULL REFERENCES game_account_observations(id),
        result TEXT NOT NULL CHECK(result IN ('match', 'no_match', 'review')),
        truth TEXT NOT NULL CHECK(truth IN ('true', 'false', 'unknown')),
        reasons_json TEXT NOT NULL,
        evaluated_at TEXT NOT NULL,
        FOREIGN KEY (plan_id, version) REFERENCES monitoring_plan_versions(plan_id, version)
    )
    """,
    """
    CREATE INDEX IF NOT EXISTS idx_monitoring_plan_matches_history
    ON monitoring_plan_matches(plan_id, id DESC)
    """,
)
