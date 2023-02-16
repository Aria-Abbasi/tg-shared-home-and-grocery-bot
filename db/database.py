"""Async SQLite access with WAL, foreign keys, and ordered migrations."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import UTC, datetime
from pathlib import Path

import aiosqlite

from db.migrations import MIGRATIONS

BUSY_TIMEOUT_MS = 5_000
SYNCHRONOUS = "NORMAL"


class DatabaseError(RuntimeError):
    """Raised when the database is used after it was closed."""


class Database:
    """Connection factory and migration runner over aiosqlite.

    Every operation gets a short-lived connection configured with the same
    pragmas. Write transactions use BEGIN IMMEDIATE so concurrent handlers
    serialize instead of failing on a deferred lock upgrade.
    """

    def __init__(self, path: str | Path) -> None:
        self._path = Path(path)
        self._initialized = False
        self._closed = False
        self._init_lock = asyncio.Lock()

    @property
    def path(self) -> Path:
        return self._path

    @property
    def initialized(self) -> bool:
        return self._initialized

    async def initialize(self) -> None:
        """Create the parent directory, apply pragmas, and run pending migrations."""

        async with self._init_lock:
            if self._closed:
                raise DatabaseError("database has been closed")
            self._path.parent.mkdir(parents=True, exist_ok=True)
            async with aiosqlite.connect(self._path) as connection:
                await self._configure(connection)
                await self._migrate(connection)
            self._initialized = True

    async def close(self) -> None:
        self._closed = True
        self._initialized = False

    @asynccontextmanager
    async def connect(self, *, transaction: bool = False) -> AsyncIterator[aiosqlite.Connection]:
        if self._closed:
            raise DatabaseError("database has been closed")
        if not self._initialized:
            await self.initialize()
        connection = await aiosqlite.connect(self._path)
        try:
            await self._configure(connection)
            if transaction:
                await connection.execute("BEGIN IMMEDIATE")
            yield connection
            if transaction:
                await connection.commit()
        except BaseException:
            if transaction:
                await connection.rollback()
            raise
        finally:
            await connection.close()

    @asynccontextmanager
    async def transaction(self) -> AsyncIterator[aiosqlite.Connection]:
        """Run a write block atomically under an immediate write lock."""

        async with self.connect(transaction=True) as connection:
            yield connection

    async def _configure(self, connection: aiosqlite.Connection) -> None:
        connection.row_factory = aiosqlite.Row
        await connection.execute(f"PRAGMA busy_timeout={BUSY_TIMEOUT_MS}")
        await connection.execute("PRAGMA journal_mode=WAL")
        await connection.execute(f"PRAGMA synchronous={SYNCHRONOUS}")
        await connection.execute("PRAGMA foreign_keys=ON")
        await connection.commit()

    async def _migrate(self, connection: aiosqlite.Connection) -> None:
        await connection.execute(
            """
            CREATE TABLE IF NOT EXISTS schema_migrations (
                version INTEGER PRIMARY KEY,
                name TEXT NOT NULL,
                applied_at TEXT NOT NULL
            )
            """
        )
        await connection.commit()
        cursor = await connection.execute("SELECT version FROM schema_migrations")
        applied = {int(row["version"]) for row in await cursor.fetchall()}
        for migration in MIGRATIONS:
            if migration.version in applied:
                continue
            await connection.execute("BEGIN IMMEDIATE")
            try:
                for statement in migration.statements:
                    await connection.execute(statement)
                await connection.execute(
                    "INSERT INTO schema_migrations(version, name, applied_at) VALUES (?, ?, ?)",
                    (
                        migration.version,
                        migration.name,
                        datetime.now(UTC).isoformat(timespec="seconds"),
                    ),
                )
                await connection.commit()
            except BaseException:
                await connection.rollback()
                raise
