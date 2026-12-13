"""Async SQLite storage for nyx.

Three append-only event tables, all written through a single serialized
aiosqlite connection in WAL mode:

* ``keyword_hits``  — keyword / mention captures
* ``snipes``        — deleted messages captured by ``.snipe``
* ``command_audit`` — every command invocation, success or failure

All timestamps are UTC epoch seconds (REAL) so they sort correctly and survive
timezone changes.
"""

from __future__ import annotations

import asyncio
import json
import os
import secrets
import string
import time
from pathlib import Path
from typing import Any, Iterable, Sequence

import aiosqlite

from nyx.config import ROOT

SCHEMA = """
CREATE TABLE IF NOT EXISTS keyword_hits (
    id           INTEGER PRIMARY KEY AUTOINCREMENT,
    ts           REAL    NOT NULL,
    kind         TEXT    NOT NULL DEFAULT 'keyword',
    guild_id     INTEGER,
    guild_name   TEXT,
    channel_id   INTEGER,
    channel_name TEXT,
    author_id    INTEGER,
    author_name  TEXT,
    content      TEXT    NOT NULL,
    matched      TEXT,
    jump_url     TEXT
);
CREATE INDEX IF NOT EXISTS idx_kh_ts      ON keyword_hits(ts DESC);
CREATE INDEX IF NOT EXISTS idx_kh_channel ON keyword_hits(channel_id);
CREATE INDEX IF NOT EXISTS idx_kh_kind    ON keyword_hits(kind);

CREATE TABLE IF NOT EXISTS snipes (
    id           INTEGER PRIMARY KEY AUTOINCREMENT,
    ts           REAL    NOT NULL,
    guild_id     INTEGER,
    guild_name   TEXT,
    channel_id   INTEGER NOT NULL,
    channel_name TEXT,
    author_id    INTEGER,
    author_name  TEXT,
    content      TEXT,
    attachments  TEXT,
    jump_url     TEXT
);
CREATE INDEX IF NOT EXISTS idx_snipes_channel_ts ON snipes(channel_id, ts DESC);
CREATE INDEX IF NOT EXISTS idx_snipes_ts         ON snipes(ts DESC);

CREATE TABLE IF NOT EXISTS command_audit (
    id           INTEGER PRIMARY KEY AUTOINCREMENT,
    ts           REAL    NOT NULL,
    guild_id     INTEGER,
    guild_name   TEXT,
    channel_id   INTEGER,
    channel_name TEXT,
    author_id    INTEGER,
    author_name  TEXT,
    command      TEXT    NOT NULL,
    args         TEXT,
    success      INTEGER NOT NULL DEFAULT 1,
    error        TEXT
);
CREATE INDEX IF NOT EXISTS idx_audit_ts ON command_audit(ts DESC);

CREATE TABLE IF NOT EXISTS bookmarks (
    id           INTEGER PRIMARY KEY AUTOINCREMENT,
    ts           REAL    NOT NULL,
    message_id   INTEGER,
    guild_id     INTEGER,
    guild_name   TEXT,
    channel_id   INTEGER,
    channel_name TEXT,
    author_id    INTEGER,
    author_name  TEXT,
    content      TEXT,
    attachments  TEXT,
    jump_url     TEXT,
    saved_by     INTEGER,
    saved_by_name TEXT
);
CREATE INDEX IF NOT EXISTS idx_bookmarks_ts ON bookmarks(ts DESC);

CREATE TABLE IF NOT EXISTS last_seen (
    user_id      INTEGER PRIMARY KEY,
    ts           REAL    NOT NULL,
    username     TEXT,
    guild_id     INTEGER,
    guild_name   TEXT,
    channel_id   INTEGER,
    channel_name TEXT
);
CREATE INDEX IF NOT EXISTS idx_last_seen_ts ON last_seen(ts DESC);

CREATE TABLE IF NOT EXISTS todos (
    id       INTEGER PRIMARY KEY AUTOINCREMENT,
    ts       REAL    NOT NULL,
    owner_id INTEGER NOT NULL,
    text     TEXT    NOT NULL,
    done     INTEGER NOT NULL DEFAULT 0,
    done_ts  REAL
);
CREATE INDEX IF NOT EXISTS idx_todos_owner ON todos(owner_id, done, id);
"""

# Event tables: pruned by ``cleanup()``.
TABLES = ("keyword_hits", "snipes", "command_audit")

# User-owned tables: never auto-pruned.
USER_TABLES = ("bookmarks", "last_seen", "todos")

ALL_TABLES = TABLES + USER_TABLES


class Database:
    """Serialized async wrapper around a single SQLite file."""

    def __init__(self, path: str | Path = "data/nyx.db") -> None:
        candidate = Path(path).expanduser()
        # relative paths always resolve inside the clone, never the cwd
        self.path = candidate if candidate.is_absolute() else ROOT / candidate
        self._conn: aiosqlite.Connection | None = None
        self._lock = asyncio.Lock()

    # -- lifecycle ---------------------------------------------------------
    async def connect(self) -> "Database":
        if self._conn is not None:
            return self
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._conn = await aiosqlite.connect(str(self.path))
        self._conn.row_factory = aiosqlite.Row
        await self._conn.execute("PRAGMA journal_mode=WAL")
        await self._conn.execute("PRAGMA synchronous=NORMAL")
        await self._conn.execute("PRAGMA busy_timeout=5000")
        await self._conn.execute("PRAGMA foreign_keys=ON")
        await self._conn.executescript(SCHEMA)
        await self._conn.commit()
        return self

    async def close(self) -> None:
        if self._conn is not None:
            await self._conn.close()
            self._conn = None

    async def __aenter__(self) -> "Database":
        return await self.connect()

    async def __aexit__(self, *exc: object) -> None:
        await self.close()

    @property
    def conn(self) -> aiosqlite.Connection:
        if self._conn is None:
            raise RuntimeError("Database.connect() must be awaited first")
        return self._conn

    # -- writers -----------------------------------------------------------
    async def log_keyword_hit(
        self,
        *,
        content: str,
        matched: str = "",
        kind: str = "keyword",
        guild_id: int | None = None,
        guild_name: str | None = None,
        channel_id: int | None = None,
        channel_name: str | None = None,
        author_id: int | None = None,
        author_name: str | None = None,
        jump_url: str | None = None,
        ts: float | None = None,
    ) -> int:
        async with self._lock:
            cur = await self.conn.execute(
                """INSERT INTO keyword_hits
                   (ts, kind, guild_id, guild_name, channel_id, channel_name,
                    author_id, author_name, content, matched, jump_url)
                   VALUES (?,?,?,?,?,?,?,?,?,?,?)""",
                (ts or time.time(), kind, guild_id, guild_name, channel_id,
                 channel_name, author_id, author_name, content, matched, jump_url),
            )
            await self.conn.commit()
            return int(cur.lastrowid or 0)

    async def log_snipe(
        self,
        *,
        channel_id: int,
        content: str = "",
        guild_id: int | None = None,
        guild_name: str | None = None,
        channel_name: str | None = None,
        author_id: int | None = None,
        author_name: str | None = None,
        attachments: Sequence[str] | None = None,
        jump_url: str | None = None,
        ts: float | None = None,
    ) -> int:
        async with self._lock:
            cur = await self.conn.execute(
                """INSERT INTO snipes
                   (ts, guild_id, guild_name, channel_id, channel_name,
                    author_id, author_name, content, attachments, jump_url)
                   VALUES (?,?,?,?,?,?,?,?,?,?)""",
                (ts or time.time(), guild_id, guild_name, channel_id, channel_name,
                 author_id, author_name, content,
                 json.dumps(list(attachments or [])), jump_url),
            )
            await self.conn.commit()
            return int(cur.lastrowid or 0)

    async def log_command(
        self,
        *,
        command: str,
        args: str = "",
        success: bool = True,
        error: str | None = None,
        guild_id: int | None = None,
        guild_name: str | None = None,
        channel_id: int | None = None,
        channel_name: str | None = None,
        author_id: int | None = None,
        author_name: str | None = None,
        ts: float | None = None,
    ) -> int:
        async with self._lock:
            cur = await self.conn.execute(
                """INSERT INTO command_audit
                   (ts, guild_id, guild_name, channel_id, channel_name,
                    author_id, author_name, command, args, success, error)
                   VALUES (?,?,?,?,?,?,?,?,?,?,?)""",
                (ts or time.time(), guild_id, guild_name, channel_id, channel_name,
                 author_id, author_name, command, args, int(success), error),
            )
            await self.conn.commit()
            return int(cur.lastrowid or 0)

    # -- readers -----------------------------------------------------------
    async def _rows(self, sql: str, params: Iterable[Any] = ()) -> list[dict[str, Any]]:
        async with self._lock:
            cur = await self.conn.execute(sql, tuple(params))
            rows = await cur.fetchall()
            await cur.close()
        return [dict(row) for row in rows]

    async def search_keyword_hits(
        self, query: str | None = None, limit: int = 50, offset: int = 0
    ) -> list[dict[str, Any]]:
        limit = max(1, min(int(limit), 500))
        sql = "SELECT * FROM keyword_hits"
        params: list[Any] = []
        if query:
            sql += " WHERE content LIKE ? OR matched LIKE ? OR author_name LIKE ?"
            like = f"%{query}%"
            params += [like, like, like]
        sql += " ORDER BY ts DESC LIMIT ? OFFSET ?"
        params += [limit, max(0, int(offset))]
        return await self._rows(sql, params)

    async def search_snipes(
        self, query: str | None = None, limit: int = 50, offset: int = 0
    ) -> list[dict[str, Any]]:
        limit = max(1, min(int(limit), 500))
        sql = "SELECT * FROM snipes"
        params: list[Any] = []
        if query:
            sql += " WHERE content LIKE ? OR author_name LIKE ? OR channel_name LIKE ?"
            like = f"%{query}%"
            params += [like, like, like]
        sql += " ORDER BY ts DESC LIMIT ? OFFSET ?"
        params += [limit, max(0, int(offset))]
        return await self._rows(sql, params)

    async def search_audit(
        self, query: str | None = None, limit: int = 50, offset: int = 0
    ) -> list[dict[str, Any]]:
        limit = max(1, min(int(limit), 500))
        sql = "SELECT * FROM command_audit"
        params: list[Any] = []
        if query:
            sql += " WHERE command LIKE ? OR args LIKE ? OR author_name LIKE ?"
            like = f"%{query}%"
            params += [like, like, like]
        sql += " ORDER BY ts DESC LIMIT ? OFFSET ?"
        params += [limit, max(0, int(offset))]
        return await self._rows(sql, params)

    async def search_events(
        self, query: str | None = None, limit: int = 50
    ) -> dict[str, list[dict[str, Any]]]:
        """Unified search used by the dashboard table."""
        return {
            "keyword_hits": await self.search_keyword_hits(query, limit),
            "snipes": await self.search_snipes(query, limit),
        }

    async def last_snipe(self, channel_id: int) -> dict[str, Any] | None:
        rows = await self._rows(
            "SELECT * FROM snipes WHERE channel_id = ? ORDER BY ts DESC LIMIT 1",
            (channel_id,),
        )
        return rows[0] if rows else None

    async def count(self, table: str) -> int:
        if table not in ALL_TABLES:
            raise ValueError(f"unknown table {table!r}")
        rows = await self._rows(f"SELECT COUNT(*) AS n FROM {table}")
        return int(rows[0]["n"])

    # -- bookmarks ---------------------------------------------------------
    async def add_bookmark(
        self,
        *,
        content: str = "",
        message_id: int | None = None,
        guild_id: int | None = None,
        guild_name: str | None = None,
        channel_id: int | None = None,
        channel_name: str | None = None,
        author_id: int | None = None,
        author_name: str | None = None,
        attachments: Sequence[str] | None = None,
        jump_url: str | None = None,
        saved_by: int | None = None,
        saved_by_name: str | None = None,
        ts: float | None = None,
    ) -> int:
        async with self._lock:
            cur = await self.conn.execute(
                """INSERT INTO bookmarks
                   (ts, message_id, guild_id, guild_name, channel_id, channel_name,
                    author_id, author_name, content, attachments, jump_url,
                    saved_by, saved_by_name)
                   VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                (ts or time.time(), message_id, guild_id, guild_name, channel_id,
                 channel_name, author_id, author_name, content,
                 json.dumps(list(attachments or [])), jump_url, saved_by,
                 saved_by_name),
            )
            await self.conn.commit()
            return int(cur.lastrowid or 0)

    async def list_bookmarks(
        self, query: str | None = None, limit: int = 50, offset: int = 0
    ) -> list[dict[str, Any]]:
        limit = max(1, min(int(limit), 500))
        sql = "SELECT * FROM bookmarks"
        params: list[Any] = []
        if query:
            sql += " WHERE content LIKE ? OR author_name LIKE ? OR channel_name LIKE ?"
            like = f"%{query}%"
            params += [like, like, like]
        sql += " ORDER BY ts DESC LIMIT ? OFFSET ?"
        params += [limit, max(0, int(offset))]
        return await self._rows(sql, params)

    async def delete_bookmark(self, bookmark_id: int) -> bool:
        async with self._lock:
            cur = await self.conn.execute(
                "DELETE FROM bookmarks WHERE id = ?", (int(bookmark_id),)
            )
            await self.conn.commit()
            return (cur.rowcount or 0) > 0

    # -- last seen ---------------------------------------------------------
    async def record_seen(
        self,
        user_id: int,
        *,
        username: str | None = None,
        guild_id: int | None = None,
        guild_name: str | None = None,
        channel_id: int | None = None,
        channel_name: str | None = None,
        ts: float | None = None,
    ) -> None:
        """Upsert the most recent activity for a user."""
        async with self._lock:
            await self.conn.execute(
                """INSERT INTO last_seen
                   (user_id, ts, username, guild_id, guild_name, channel_id, channel_name)
                   VALUES (?,?,?,?,?,?,?)
                   ON CONFLICT(user_id) DO UPDATE SET
                     ts=excluded.ts,
                     username=COALESCE(excluded.username, last_seen.username),
                     guild_id=COALESCE(excluded.guild_id, last_seen.guild_id),
                     guild_name=COALESCE(excluded.guild_name, last_seen.guild_name),
                     channel_id=COALESCE(excluded.channel_id, last_seen.channel_id),
                     channel_name=COALESCE(excluded.channel_name, last_seen.channel_name)""",
                (int(user_id), ts or time.time(), username, guild_id, guild_name,
                 channel_id, channel_name),
            )
            await self.conn.commit()

    async def get_last_seen(self, user_id: int) -> dict[str, Any] | None:
        rows = await self._rows(
            "SELECT * FROM last_seen WHERE user_id = ?", (int(user_id),)
        )
        return rows[0] if rows else None

    # -- todos -------------------------------------------------------------
    async def add_todo(self, owner_id: int, text: str, ts: float | None = None) -> int:
        async with self._lock:
            cur = await self.conn.execute(
                "INSERT INTO todos (ts, owner_id, text, done) VALUES (?,?,?,0)",
                (ts or time.time(), int(owner_id), text),
            )
            await self.conn.commit()
            return int(cur.lastrowid or 0)

    async def list_todos(
        self, owner_id: int, include_done: bool = True
    ) -> list[dict[str, Any]]:
        sql = "SELECT * FROM todos WHERE owner_id = ?"
        if not include_done:
            sql += " AND done = 0"
        sql += " ORDER BY done ASC, id ASC"
        return await self._rows(sql, (int(owner_id),))

    async def complete_todo(self, owner_id: int, todo_id: int) -> bool:
        async with self._lock:
            cur = await self.conn.execute(
                "UPDATE todos SET done = 1, done_ts = ? WHERE id = ? AND owner_id = ?",
                (time.time(), int(todo_id), int(owner_id)),
            )
            await self.conn.commit()
            return (cur.rowcount or 0) > 0

    async def remove_todo(self, owner_id: int, todo_id: int) -> bool:
        async with self._lock:
            cur = await self.conn.execute(
                "DELETE FROM todos WHERE id = ? AND owner_id = ?",
                (int(todo_id), int(owner_id)),
            )
            await self.conn.commit()
            return (cur.rowcount or 0) > 0

    # -- maintenance -------------------------------------------------------
    async def cleanup(self, days: int = 30) -> dict[str, int]:
        """Delete rows older than ``days``; returns per-table deletion counts."""
        cutoff = time.time() - max(0, days) * 86400
        removed: dict[str, int] = {}
        async with self._lock:
            for table in TABLES:
                cur = await self.conn.execute(
                    f"DELETE FROM {table} WHERE ts < ?", (cutoff,)
                )
                removed[table] = cur.rowcount or 0
            await self.conn.commit()
        return removed

TEMP_DB_PATH = os.path.expanduser("/root/nyx-tempdb/tempdb.db")


async def generate_temp_code() -> str:
    return "".join(secrets.choice(string.ascii_letters + string.digits) for _ in range(12))


async def store_temp_code(code: str, ttl_seconds: int = 60) -> None:
    async with aiosqlite.connect(TEMP_DB_PATH) as conn:
        await conn.execute(
            "INSERT INTO temp_passwords(code, created_at, used_at, expires_at) VALUES(?,?,0,?)"
            , (code, time.time(), time.time() + ttl_seconds)
        )
        await conn.commit()


async def validate_temp_code(code: str) -> bool:
    async with aiosqlite.connect(TEMP_DB_PATH) as conn:
        cur = await conn.execute(
            "SELECT id FROM temp_passwords WHERE code = ? AND used_at = 0 AND expires_at > ?",
            (code, time.time()),
        )
        row = await cur.fetchone()
        if row:
            await conn.execute(
                "UPDATE temp_passwords SET used_at = ? WHERE id = ?",
                (time.time(), row[0]),
            )
            await conn.commit()
            return True
        return False


async def get_current_temp_code() -> str | None:
    async with aiosqlite.connect(TEMP_DB_PATH) as conn:
        cur = await conn.execute(
            "SELECT code FROM temp_passwords WHERE used_at = 0 AND expires_at > ? ORDER BY created_at ASC LIMIT 1",
            (time.time(),),
        )
        row = await cur.fetchone()
        return row[0] if row else None


async def cleanup_temp_codes() -> int:
    async with aiosqlite.connect(TEMP_DB_PATH) as conn:
        cur = await conn.execute(
            "DELETE FROM temp_passwords WHERE expires_at < ?",
            (time.time(),),
        )
        await conn.commit()
        return cur.rowcount
