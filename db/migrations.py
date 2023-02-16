"""Ordered schema migrations applied by the Database class."""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True, slots=True)
class Migration:
    version: int
    name: str
    statements: tuple[str, ...]


CORE_SCHEMA = (
    """
    CREATE TABLE households (
        id TEXT PRIMARY KEY,
        title TEXT NOT NULL,
        created_at TEXT NOT NULL
    )
    """,
    """
    CREATE TABLE household_members (
        household_id TEXT NOT NULL REFERENCES households(id) ON DELETE CASCADE,
        user_id INTEGER NOT NULL,
        role TEXT NOT NULL CHECK (role IN ('owner', 'member')),
        joined_at TEXT NOT NULL,
        PRIMARY KEY (household_id, user_id)
    )
    """,
    """
    CREATE TABLE pantry_items (
        id TEXT PRIMARY KEY,
        household_id TEXT NOT NULL REFERENCES households(id) ON DELETE CASCADE,
        name TEXT NOT NULL,
        quantity REAL NOT NULL CHECK (quantity > 0),
        unit TEXT NOT NULL,
        category TEXT NOT NULL,
        location TEXT NOT NULL CHECK (location IN ('fridge', 'freezer', 'pantry')),
        expires_on TEXT,
        barcode TEXT,
        created_at TEXT NOT NULL,
        consumed_at TEXT
    )
    """,
    """
    CREATE TABLE shopping_items (
        id TEXT PRIMARY KEY,
        household_id TEXT NOT NULL REFERENCES households(id) ON DELETE CASCADE,
        name TEXT NOT NULL,
        quantity REAL NOT NULL CHECK (quantity > 0),
        unit TEXT NOT NULL,
        category TEXT NOT NULL,
        status TEXT NOT NULL CHECK (status IN ('open', 'bought', 'removed')),
        added_by INTEGER NOT NULL,
        created_at TEXT NOT NULL,
        bought_at TEXT,
        pantry_item_id TEXT REFERENCES pantry_items(id) ON DELETE SET NULL
    )
    """,
    """
    CREATE TABLE barcode_cache (
        barcode TEXT PRIMARY KEY,
        name TEXT NOT NULL,
        brand TEXT,
        category TEXT NOT NULL,
        updated_at TEXT NOT NULL
    )
    """,
    """
    CREATE TABLE group_messages (
        household_id TEXT NOT NULL REFERENCES households(id) ON DELETE CASCADE,
        chat_id INTEGER NOT NULL,
        message_id INTEGER NOT NULL,
        kind TEXT NOT NULL,
        updated_at TEXT NOT NULL,
        PRIMARY KEY (household_id, kind)
    )
    """,
    """
    CREATE TABLE action_log (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        household_id TEXT NOT NULL,
        user_id INTEGER NOT NULL,
        action TEXT NOT NULL,
        payload_json TEXT NOT NULL,
        created_at TEXT NOT NULL
    )
    """,
)

QUERY_INDEXES = (
    "CREATE INDEX idx_shopping_status ON shopping_items(household_id, status, category)",
    "CREATE INDEX idx_pantry_expiry ON pantry_items(household_id, consumed_at, expires_on)",
    "CREATE INDEX idx_pantry_name ON pantry_items(household_id, name COLLATE NOCASE)",
    "CREATE INDEX idx_action_log_lookup ON action_log(household_id, action, created_at)",
    "CREATE INDEX idx_members_user ON household_members(user_id)",
)

JOB_DEDUPE = (
    """
    CREATE TABLE job_dedupe (
        key TEXT PRIMARY KEY,
        household_id TEXT NOT NULL,
        action TEXT NOT NULL,
        created_at TEXT NOT NULL
    )
    """,
    "CREATE INDEX idx_job_dedupe_household ON job_dedupe(household_id, action)",
)

MIGRATIONS: tuple[Migration, ...] = (
    Migration(1, "core_schema", CORE_SCHEMA),
    Migration(2, "query_indexes", QUERY_INDEXES),
    Migration(3, "job_dedupe", JOB_DEDUPE),
)
