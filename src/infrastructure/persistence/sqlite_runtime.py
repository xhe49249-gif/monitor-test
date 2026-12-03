"""Resolve and check the database selected by the running API."""

import hashlib
import os
import sqlite3
from contextlib import closing
from dataclasses import dataclass
from pathlib import Path

from src.infrastructure.persistence.sqlite_connection import get_database_path


@dataclass(frozen=True)
class SqliteRuntime:
    path: Path
    mode: str

    @classmethod
    def from_environment(cls) -> "SqliteRuntime":
        mode = os.getenv("APP_RUNTIME_MODE", "normal").strip().lower()
        if mode not in {"normal", "inspection"}:
            raise RuntimeError("APP_RUNTIME_MODE 必须是 normal 或 inspection")

        path = Path(get_database_path()).expanduser().resolve()
        expected_value = os.getenv("APP_EXPECTED_DATABASE_FILE", "").strip()
        if expected_value:
            expected = Path(expected_value).expanduser()
            if not expected.is_absolute():
                raise RuntimeError("APP_EXPECTED_DATABASE_FILE 必须是绝对路径")
            if os.path.normcase(str(path)) != os.path.normcase(str(expected.resolve())):
                raise RuntimeError(f"SQLite 路径与预期不符。实际 {path}，预期 {expected}")
        elif mode == "inspection":
            raise RuntimeError("只读检查模式需要显式设置 APP_EXPECTED_DATABASE_FILE")
        return cls(path, mode)

    @property
    def database_id(self) -> str:
        return hashlib.sha256(os.path.normcase(str(self.path)).encode("utf-8")).hexdigest()

    def check(self) -> None:
        with closing(sqlite3.connect(f"{self.path.as_uri()}?mode=ro", uri=True, timeout=2)) as connection:
            database = next(row[2] for row in connection.execute("PRAGMA database_list") if row[1] == "main")
            if os.path.normcase(str(Path(database).resolve())) != os.path.normcase(str(self.path)):
                raise sqlite3.OperationalError("SQLite 连接路径与运行配置不符")
            entry = connection.execute(
                "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'game_accounts'"
            ).fetchone()
            if entry is None:
                raise sqlite3.OperationalError("SQLite 缺少账号数据表")
