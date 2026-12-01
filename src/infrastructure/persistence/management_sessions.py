"""Durable, revocable browser sessions for the management UI."""
import hashlib
import hmac
import json
from contextlib import contextmanager
from time import time

from src.infrastructure.persistence.sqlite_connection import sqlite_connection


COOKIE_RENEW_INTERVAL = 24 * 60 * 60


@contextmanager
def _storage():
    with sqlite_connection() as conn, conn:
        conn.execute(
            """CREATE TABLE IF NOT EXISTS management_sessions (
                token_hash BLOB PRIMARY KEY NOT NULL,
                credential_tag BLOB NOT NULL,
                renewed_at INTEGER NOT NULL
            )"""
        )
        yield conn


def _token_hash(token: str) -> bytes:
    return hashlib.sha256(token.encode()).digest()


def _credential_tag(token: str, username: str, password: str) -> bytes:
    # Bind the session to the current credentials without storing a password verifier.
    credentials = json.dumps([username, password], ensure_ascii=False).encode()
    return hmac.digest(token.encode(), credentials, "sha256")


def create_session(token: str, username: str, password: str, previous: str | None) -> None:
    with _storage() as conn:
        if previous:
            conn.execute("DELETE FROM management_sessions WHERE token_hash = ?", (_token_hash(previous),))
        conn.execute(
            "INSERT INTO management_sessions (token_hash, credential_tag, renewed_at) VALUES (?, ?, ?)",
            (_token_hash(token), _credential_tag(token, username, password), int(time())),
        )


def revoke_session(token: str) -> None:
    with _storage() as conn:
        conn.execute("DELETE FROM management_sessions WHERE token_hash = ?", (_token_hash(token),))


def check_session(token: str, username: str, password: str, *, renew_cookie: bool) -> tuple[bool, bool]:
    """Return whether access is valid and whether this response should refresh the cookie."""
    digest = _token_hash(token)
    with _storage() as conn:
        row = conn.execute(
            "SELECT credential_tag, renewed_at FROM management_sessions WHERE token_hash = ?", (digest,)
        ).fetchone()
        if row is None or not hmac.compare_digest(row["credential_tag"], _credential_tag(token, username, password)):
            return False, False
        now = int(time())
        if renew_cookie and now - row["renewed_at"] >= COOKIE_RENEW_INTERVAL:
            conn.execute("UPDATE management_sessions SET renewed_at = ? WHERE token_hash = ?", (now, digest))
            return True, True
        return True, False
