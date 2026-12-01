import asyncio
import json
import sys

import spider_v2
from src.domain.models.task import Task


def test_cli_runs_single_task_by_stable_id(tmp_path, monkeypatch):
    state = tmp_path / "state.json"
    state.write_text("{}", encoding="utf-8")
    monkeypatch.setattr(spider_v2, "STATE_FILE", str(state))
    monkeypatch.setattr(sys, "argv", ["spider_v2.py", "--task-id", "47", "--debug-limit", "3"])
    calls = []

    class FakeRepository:
        async def find_by_id(self, task_id):
            calls.append(task_id)
            return Task(id=task_id, task_name="Same name", keyword="sony", keyword_rules=["a7m4"])

    async def fake_scrape(task_config, debug_limit):
        calls.append((task_config["id"], task_config["keyword_rules"], debug_limit))
        return 1

    monkeypatch.setattr(spider_v2, "SqliteTaskRepository", FakeRepository)
    monkeypatch.setattr(spider_v2, "scrape_xianyu", fake_scrape)

    asyncio.run(spider_v2.main())

    assert calls == [47, (47, ["a7m4"], 3)]


def test_cli_reads_legacy_config_without_prompt_and_skips_former_ai_tasks(tmp_path, monkeypatch):
    config = tmp_path / "config.json"
    config.write_text(json.dumps([
        {
            "task_name": "Legacy AI", "enabled": True, "decision_mode": "ai",
            "keyword_rules": ["obsolete"], "ai_prompt_file": "missing_prompt.txt",
        },
        {
            "task_name": "Keyword", "enabled": True, "decision_mode": "keyword",
            "keyword_rules": "keyword1,keyword2", "ai_prompt_file": "missing_prompt.txt",
        },
    ]), encoding="utf-8")
    state = tmp_path / "state.json"
    state.write_text("{}", encoding="utf-8")
    monkeypatch.setattr(spider_v2, "STATE_FILE", str(state))
    monkeypatch.setattr(sys, "argv", ["spider_v2.py", "--config", str(config)])
    captured = []

    async def fake_scrape(task_config, debug_limit):
        captured.append(task_config)
        return 1

    monkeypatch.setattr(spider_v2, "scrape_xianyu", fake_scrape)
    asyncio.run(spider_v2.main())

    assert captured == [{"id": 1, "task_name": "Keyword", "enabled": True,
                         "keyword_rules": ["keyword1", "keyword2"]}]

