"""SQLite 任务仓储。"""

from __future__ import annotations

import asyncio
import json

from src.domain.models.task import Task, TaskUpdate
from src.domain.repositories.task_repository import TaskRepository
from src.infrastructure.persistence.sqlite_bootstrap import (
    TASK_CONFIG_COLUMNS,
    bootstrap_sqlite_storage,
    insert_task_row,
)
from src.infrastructure.persistence.sqlite_connection import TASK_ID_SEQUENCE_KEY, sqlite_connection


def _row_to_task(row) -> Task:
    payload = dict(row)
    payload["keyword_rules"] = json.loads(payload.pop("keyword_rules_json") or "[]")
    return Task.model_validate(payload)


def _task_values(task: Task) -> dict:
    values = task.model_dump()
    values["keyword_rules_json"] = json.dumps(values.pop("keyword_rules"), ensure_ascii=False)
    return values


def _find_task(conn, task_id: int) -> Task | None:
    row = conn.execute("SELECT * FROM tasks WHERE id = ?", (task_id,)).fetchone()
    return _row_to_task(row) if row is not None else None


def _write_config(conn, task: Task) -> None:
    assignments = ", ".join(f"{column} = :{column}" for column in TASK_CONFIG_COLUMNS)
    conn.execute(f"UPDATE tasks SET {assignments} WHERE id = :id", _task_values(task))


class SqliteTaskRepository(TaskRepository):
    def __init__(
        self,
        db_path: str | None = None,
        legacy_config_file: str | None = "config.json",
    ):
        self.db_path = db_path
        self.legacy_config_file = legacy_config_file

    async def find_all(self) -> list[Task]:
        return await asyncio.to_thread(self._find_all_sync)

    async def find_by_id(self, task_id: int) -> Task | None:
        return await asyncio.to_thread(self._find_by_id_sync, task_id)

    async def save(self, task: Task) -> Task:
        return await asyncio.to_thread(self._save_sync, task)

    async def update(self, task_id: int, changes: TaskUpdate) -> Task | None:
        return await asyncio.to_thread(self._update_sync, task_id, changes)

    async def set_running(self, task_id: int, is_running: bool) -> Task | None:
        return await asyncio.to_thread(self._set_running_sync, task_id, is_running)

    async def delete(self, task_id: int) -> bool:
        return await asyncio.to_thread(self._delete_sync, task_id)

    def _bootstrap(self) -> None:
        bootstrap_sqlite_storage(self.db_path, legacy_config_file=self.legacy_config_file)

    def _find_all_sync(self) -> list[Task]:
        self._bootstrap()
        with sqlite_connection(self.db_path) as conn:
            return [_row_to_task(row) for row in conn.execute("SELECT * FROM tasks ORDER BY id")]

    def _find_by_id_sync(self, task_id: int) -> Task | None:
        self._bootstrap()
        with sqlite_connection(self.db_path) as conn:
            return _find_task(conn, task_id)

    def _save_sync(self, task: Task) -> Task:
        self._bootstrap()
        with sqlite_connection(self.db_path) as conn, conn:
            conn.execute("BEGIN IMMEDIATE")
            if task.id is not None:
                existing = _find_task(conn, task.id)
                if existing is None:
                    raise ValueError(f"任务 {task.id} 不存在")
                _write_config(conn, task)
                return task.model_copy(update={"is_running": existing.is_running})

            sequence = conn.execute(
                "SELECT value FROM app_metadata WHERE key = ?",
                (TASK_ID_SEQUENCE_KEY,),
            ).fetchone()
            task_id = int(sequence["value"]) + 1
            conn.execute(
                "UPDATE app_metadata SET value = ? WHERE key = ?",
                (str(task_id), TASK_ID_SEQUENCE_KEY),
            )
            task = task.model_copy(update={"id": task_id})
            insert_task_row(conn, _task_values(task))
            return task

    def _update_sync(self, task_id: int, changes: TaskUpdate) -> Task | None:
        self._bootstrap()
        with sqlite_connection(self.db_path) as conn, conn:
            conn.execute("BEGIN IMMEDIATE")
            task = _find_task(conn, task_id)
            if task is None:
                return None
            updated = task.apply_update(changes)
            _write_config(conn, updated)
            return updated

    def _set_running_sync(self, task_id: int, is_running: bool) -> Task | None:
        self._bootstrap()
        with sqlite_connection(self.db_path) as conn, conn:
            conn.execute("UPDATE tasks SET is_running = ? WHERE id = ?", (is_running, task_id))
            return _find_task(conn, task_id)

    def _delete_sync(self, task_id: int) -> bool:
        self._bootstrap()
        with sqlite_connection(self.db_path) as conn, conn:
            return conn.execute("DELETE FROM tasks WHERE id = ?", (task_id,)).rowcount > 0
