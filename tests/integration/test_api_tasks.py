import asyncio
import json

from src.infrastructure.persistence.sqlite_connection import init_schema, sqlite_connection
from src.infrastructure.persistence.sqlite_task_repository import SqliteTaskRepository


def test_create_list_update_delete_task(api_client, sample_task_payload):
    response = api_client.post("/api/tasks/", json=sample_task_payload)
    assert response.status_code == 200
    created = response.json()["task"]
    task_id = created["id"]
    assert created["task_name"] == sample_task_payload["task_name"]
    assert created["keyword_rules"] == sample_task_payload["keyword_rules"]
    assert created["next_run_at"] == "2026-03-19T08:15:00+08:00"
    assert {"decision_mode", "ai_prompt_criteria_file", "analyze_images"}.isdisjoint(created)

    response = api_client.get("/api/tasks")
    assert response.status_code == 200
    assert response.json() == [created]

    response = api_client.patch(
        f"/api/tasks/{task_id}",
        json={"enabled": False, "description": "edited", "keyword_rules": ["edited keyword"]},
    )
    assert response.status_code == 200
    updated = response.json()["task"]
    assert updated["enabled"] is False
    assert updated["description"] == "edited"
    assert updated["keyword_rules"] == ["edited keyword"]
    assert updated["next_run_at"] is None

    assert api_client.delete(f"/api/tasks/{task_id}").status_code == 200
    assert api_client.get("/api/tasks").json() == []


def test_start_stop_task_updates_status(api_client, api_context, sample_task_payload):
    response = api_client.post("/api/tasks/", json=sample_task_payload)
    assert response.status_code == 200
    task_id = response.json()["task"]["id"]

    assert api_client.post(f"/api/tasks/start/{task_id}").status_code == 200
    assert api_client.get(f"/api/tasks/{task_id}").json()["is_running"] is True
    assert api_client.post(f"/api/tasks/start/{task_id}").status_code == 409
    assert api_client.post(f"/api/tasks/stop/{task_id}").status_code == 200
    assert api_client.get(f"/api/tasks/{task_id}").json()["is_running"] is False

    process_service = api_context["process_service"]
    assert process_service.started == [(task_id, sample_task_payload["task_name"])]
    assert process_service.stopped == [task_id]


def test_task_requires_keyword_rules_before_enabling(api_client, sample_task_payload):
    payload = {**sample_task_payload, "keyword_rules": []}
    assert api_client.post("/api/tasks/", json=payload).status_code == 422

    response = api_client.post("/api/tasks/", json={**payload, "enabled": False})
    task_id = response.json()["task"]["id"]
    assert response.status_code == 200
    assert api_client.patch(f"/api/tasks/{task_id}", json={"enabled": True}).status_code == 400

    response = api_client.patch(f"/api/tasks/{task_id}", json={"enabled": True, "keyword_rules": ["a7m4"]})
    assert response.status_code == 200
    assert response.json()["task"]["enabled"] is True


def test_create_task_accepts_cron_alias(api_client, sample_task_payload):
    response = api_client.post("/api/tasks/", json={**sample_task_payload, "cron": "@daily"})

    assert response.status_code == 200
    assert response.json()["task"]["cron"] == "0 0 * * *"


def test_create_task_rejects_fixed_account_strategy_without_state_file(api_client, sample_task_payload):
    response = api_client.post("/api/tasks/", json={**sample_task_payload, "account_strategy": "fixed"})

    assert response.status_code == 422


def test_create_task_accepts_rotate_account_strategy(api_client, sample_task_payload):
    response = api_client.post("/api/tasks/", json={**sample_task_payload, "account_strategy": "rotate"})

    assert response.status_code == 200
    assert response.json()["task"]["account_strategy"] == "rotate"


def test_update_task_accepts_six_field_cron_expression(api_client, sample_task_payload):
    response = api_client.post("/api/tasks/", json=sample_task_payload)
    task_id = response.json()["task"]["id"]

    response = api_client.patch(f"/api/tasks/{task_id}", json={"cron": "0 0 8 * * *"})

    assert response.status_code == 200
    assert api_client.get(f"/api/tasks/{task_id}").json()["cron"] == "0 0 8 * * *"


def test_create_task_rejects_invalid_cron_expression(api_client, sample_task_payload):
    response = api_client.post("/api/tasks/", json={**sample_task_payload, "cron": "every day at 8"})

    assert response.status_code == 422


def seed_result_and_price(conn, keyword):
    conn.execute(
        """INSERT INTO result_items (
            result_filename, keyword, task_name, crawl_time, item_id, link_unique_key,
            is_recommended, keyword_hit_count, raw_json
        ) VALUES (?, ?, 'history', '2026-01-01', 'old', 'old', 0, 0, '{}')""",
        (keyword + "_full_data.jsonl", keyword),
    )
    conn.execute(
        """INSERT INTO price_snapshots (
            keyword_slug, keyword, task_name, snapshot_time, snapshot_day, run_id,
            item_id, price, tags_json
        ) VALUES (?, ?, 'history', '2026-01-01', '2026-01-01', 'old', 'old', 42, '[]')""",
        (keyword.replace(" ", "_"), keyword),
    )


def test_delete_preserves_shared_data_and_does_not_reuse_ids(api_client, api_context, sample_task_payload):
    first = api_client.post("/api/tasks/", json=sample_task_payload).json()["task"]
    second = api_client.post(
        "/api/tasks/", json={**sample_task_payload, "task_name": "same keyword"}
    ).json()["task"]
    path = str(api_context["db_path"])
    with sqlite_connection(path) as conn, conn:
        seed_result_and_price(conn, sample_task_payload["keyword"])
        seed_result_and_price(conn, "another keyword")

    assert api_client.post(f"/api/tasks/start/{first['id']}").status_code == 200
    assert api_client.delete(f"/api/tasks/{first['id']}").status_code == 200
    assert api_client.get(f"/api/tasks/{second['id']}").status_code == 200
    assert api_client.delete(f"/api/tasks/{second['id']}").status_code == 200

    assert api_context["process_service"].stopped == [first["id"], second["id"]]
    replacement = api_client.post("/api/tasks/", json=sample_task_payload).json()["task"]
    assert replacement["id"] > second["id"]
    with sqlite_connection(path) as conn:
        assert conn.execute("SELECT COUNT(*) FROM result_items").fetchone()[0] == 2
        assert conn.execute("SELECT COUNT(*) FROM price_snapshots").fetchone()[0] == 2


def test_migrates_existing_task_schema_with_history_and_stable_ids(tmp_path):
    path = str(tmp_path / "old.sqlite3")
    with sqlite_connection(path) as conn, conn:
        init_schema(conn)
        conn.execute("ALTER TABLE tasks ADD COLUMN decision_mode TEXT NOT NULL DEFAULT 'ai'")
        conn.execute("ALTER TABLE tasks ADD COLUMN ai_prompt_criteria_file TEXT")
        conn.execute(
            """INSERT INTO tasks (
                id, task_name, enabled, keyword, max_pages, personal_only, account_strategy,
                free_shipping, keyword_rules_json, is_running, decision_mode, ai_prompt_criteria_file
            ) VALUES
                (4, 'former mode', 1, 'history', 3, 1, 'auto', 1, '["unused"]', 1, 'ai', 'old.txt'),
                (9, 'existing keywords', 1, 'history', 3, 1, 'auto', 1, '["use"]', 0, 'keyword', '')"""
        )
        seed_result_and_price(conn, "history")

    async def migrate_twice():
        repository = SqliteTaskRepository(db_path=path, legacy_config_file=None)
        first = await repository.find_all()
        assert await repository.find_all() == first
        return first

    legacy, existing = asyncio.run(migrate_twice())
    assert (legacy.id, legacy.enabled, legacy.is_running, legacy.keyword_rules) == (4, False, False, [])
    assert (existing.id, existing.enabled, existing.keyword_rules) == (9, True, ["use"])
    with sqlite_connection(path) as conn:
        assert "decision_mode" not in {row["name"] for row in conn.execute("PRAGMA table_info(tasks)")}
        archive = conn.execute(
            "SELECT value FROM app_metadata WHERE key = 'archive:task_before_keyword_migration:4'"
        ).fetchone()[0]
        assert json.loads(archive)["ai_prompt_criteria_file"] == "old.txt"
        assert conn.execute("SELECT item_id FROM result_items").fetchone()[0] == "old"
        assert conn.execute("SELECT price FROM price_snapshots").fetchone()[0] == 42

