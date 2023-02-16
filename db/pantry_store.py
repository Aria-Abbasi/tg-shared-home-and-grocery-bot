"""Repositories for households, shopping lists, pantry stock, and bot state.

All SQL is parameterised. Timestamps are ISO-8601 UTC strings, dates are
YYYY-MM-DD strings, and quantities are REAL values greater than zero.
"""

from __future__ import annotations

import json
import math
from datetime import date, datetime, timedelta
from uuid import uuid4

from db.database import Database
from db.models import (
    ActionLogEntry,
    BarcodeEntry,
    GroupMessage,
    Household,
    HouseholdMember,
    InventorySummary,
    MoveResult,
    PantryItem,
    ShoppingCounts,
    ShoppingItem,
)
from nlp.taxonomy import (
    CATEGORY_ORDER,
    LOCATIONS,
    default_location,
    normalize_category,
    normalize_unit,
)
from time_utils import from_iso, to_day, to_iso


class StoreError(ValueError):
    """Base class for repository validation failures."""


class InvalidQuantityError(StoreError):
    """Raised when a quantity is zero, negative, or not finite."""


class ShoppingItemNotFound(StoreError):
    """Raised when a shopping item does not exist in the household."""


class PantryItemNotFound(StoreError):
    """Raised when a pantry item does not exist in the household."""


def _validate_quantity(quantity: float) -> float:
    try:
        value = float(quantity)
    except (TypeError, ValueError):
        raise InvalidQuantityError("quantity must be a number") from None
    if not math.isfinite(value) or value <= 0:
        raise InvalidQuantityError("quantity must be greater than zero")
    return value


def _clean_name(name: str) -> str:
    cleaned = " ".join((name or "").split())
    if not cleaned:
        raise StoreError("name must not be empty")
    if len(cleaned) > 80:
        raise StoreError("name must be at most 80 characters")
    return cleaned


def _shopping_item(row) -> ShoppingItem:
    return ShoppingItem(
        id=row["id"],
        household_id=row["household_id"],
        name=row["name"],
        quantity=float(row["quantity"]),
        unit=row["unit"],
        category=row["category"],
        status=row["status"],
        added_by=int(row["added_by"]),
        created_at=from_iso(row["created_at"]),
        bought_at=from_iso(row["bought_at"]) if row["bought_at"] else None,
        pantry_item_id=row["pantry_item_id"],
    )


def _pantry_item(row) -> PantryItem:
    return PantryItem(
        id=row["id"],
        household_id=row["household_id"],
        name=row["name"],
        quantity=float(row["quantity"]),
        unit=row["unit"],
        category=row["category"],
        location=row["location"],
        expires_on=date.fromisoformat(row["expires_on"]) if row["expires_on"] else None,
        barcode=row["barcode"],
        created_at=from_iso(row["created_at"]),
        consumed_at=from_iso(row["consumed_at"]) if row["consumed_at"] else None,
    )


def _household(row) -> Household:
    return Household(id=row["id"], title=row["title"], created_at=from_iso(row["created_at"]))


def _member(row) -> HouseholdMember:
    return HouseholdMember(
        household_id=row["household_id"],
        user_id=int(row["user_id"]),
        role=row["role"],
        joined_at=from_iso(row["joined_at"]),
    )


async def _fetch_shopping(connection, item_id: str) -> ShoppingItem | None:
    cursor = await connection.execute("SELECT * FROM shopping_items WHERE id = ?", (item_id,))
    row = await cursor.fetchone()
    return _shopping_item(row) if row is not None else None


async def _fetch_pantry(connection, item_id: str) -> PantryItem | None:
    cursor = await connection.execute("SELECT * FROM pantry_items WHERE id = ?", (item_id,))
    row = await cursor.fetchone()
    return _pantry_item(row) if row is not None else None


class HouseholdStore:
    """Households and their Telegram membership."""

    def __init__(self, database: Database) -> None:
        self._db = database

    async def get_or_create_default(self, title: str, now: datetime) -> Household:
        cleaned_title = " ".join((title or "").split()) or "Our Home"
        async with self._db.transaction() as connection:
            cursor = await connection.execute(
                "SELECT * FROM households ORDER BY created_at ASC, id ASC LIMIT 1"
            )
            row = await cursor.fetchone()
            if row is not None:
                return _household(row)
            household_id = uuid4().hex
            created_at = to_iso(now)
            await connection.execute(
                "INSERT INTO households(id, title, created_at) VALUES (?, ?, ?)",
                (household_id, cleaned_title, created_at),
            )
            return Household(id=household_id, title=cleaned_title, created_at=now)

    async def get(self, household_id: str) -> Household | None:
        async with self._db.connect() as connection:
            cursor = await connection.execute(
                "SELECT * FROM households WHERE id = ?", (household_id,)
            )
            row = await cursor.fetchone()
            return _household(row) if row is not None else None

    async def list_households(self) -> list[Household]:
        async with self._db.connect() as connection:
            cursor = await connection.execute(
                "SELECT * FROM households ORDER BY created_at ASC, id ASC"
            )
            return [_household(row) for row in await cursor.fetchall()]

    async def members(self, household_id: str) -> list[HouseholdMember]:
        async with self._db.connect() as connection:
            cursor = await connection.execute(
                """
                SELECT * FROM household_members
                WHERE household_id = ?
                ORDER BY joined_at ASC, user_id ASC
                """,
                (household_id,),
            )
            return [_member(row) for row in await cursor.fetchall()]

    async def member_ids(self, household_id: str) -> list[int]:
        async with self._db.connect() as connection:
            cursor = await connection.execute(
                "SELECT user_id FROM household_members WHERE household_id = ? ORDER BY user_id",
                (household_id,),
            )
            return [int(row["user_id"]) for row in await cursor.fetchall()]

    async def add_member(
        self,
        household_id: str,
        user_id: int,
        *,
        role: str = "member",
        now: datetime,
    ) -> HouseholdMember:
        if role not in {"owner", "member"}:
            raise StoreError("role must be owner or member")
        async with self._db.transaction() as connection:
            await connection.execute(
                """
                INSERT INTO household_members(household_id, user_id, role, joined_at)
                VALUES (?, ?, ?, ?)
                ON CONFLICT(household_id, user_id) DO NOTHING
                """,
                (household_id, user_id, role, to_iso(now)),
            )
            cursor = await connection.execute(
                "SELECT * FROM household_members WHERE household_id = ? AND user_id = ?",
                (household_id, user_id),
            )
            row = await cursor.fetchone()
            if row is None:
                raise StoreError("household member could not be stored")
            return _member(row)


class ShoppingStore:
    """Open shopping items and the atomic bought-to-pantry transfer."""

    def __init__(self, database: Database) -> None:
        self._db = database

    async def add_item(
        self,
        household_id: str,
        name: str,
        quantity: float,
        unit: str,
        category: str,
        added_by: int,
        now: datetime,
    ) -> ShoppingItem:
        cleaned_name = _clean_name(name)
        amount = _validate_quantity(quantity)
        item_id = uuid4().hex
        async with self._db.transaction() as connection:
            await connection.execute(
                """
                INSERT INTO shopping_items(
                    id, household_id, name, quantity, unit, category,
                    status, added_by, created_at, bought_at, pantry_item_id
                ) VALUES (?, ?, ?, ?, ?, ?, 'open', ?, ?, NULL, NULL)
                """,
                (
                    item_id,
                    household_id,
                    cleaned_name,
                    amount,
                    normalize_unit(unit),
                    normalize_category(category, cleaned_name),
                    added_by,
                    to_iso(now),
                ),
            )
            item = await _fetch_shopping(connection, item_id)
            if item is None:
                raise StoreError("shopping item could not be stored")
            return item

    async def get_item(
        self, item_id: str, household_id: str | None = None
    ) -> ShoppingItem | None:
        async with self._db.connect() as connection:
            item = await _fetch_shopping(connection, item_id)
            if item is None:
                return None
            if household_id is not None and item.household_id != household_id:
                return None
            return item

    async def list_active(self, household_id: str) -> list[ShoppingItem]:
        async with self._db.connect() as connection:
            cursor = await connection.execute(
                """
                SELECT * FROM shopping_items
                WHERE household_id = ? AND status IN ('open', 'bought')
                ORDER BY category ASC, lower(name) ASC
                """,
                (household_id,),
            )
            items = [_shopping_item(row) for row in await cursor.fetchall()]
        return sorted(
            items,
            key=lambda item: (
                CATEGORY_ORDER.get(item.category, len(CATEGORY_ORDER)),
                item.name.lower(),
            ),
        )

    async def list_open_by_category(self, household_id: str) -> dict[str, list[ShoppingItem]]:
        async with self._db.connect() as connection:
            cursor = await connection.execute(
                """
                SELECT * FROM shopping_items
                WHERE household_id = ? AND status = 'open'
                ORDER BY lower(name) ASC
                """,
                (household_id,),
            )
            rows = [_shopping_item(row) for row in await cursor.fetchall()]
        grouped: dict[str, list[ShoppingItem]] = {}
        for item in rows:
            grouped.setdefault(item.category, []).append(item)
        return {
            category: grouped[category]
            for category in sorted(
                grouped, key=lambda value: (CATEGORY_ORDER.get(value, 99), value)
            )
        }

    async def toggle_item(
        self,
        item_id: str,
        household_id: str,
        now: datetime,
        *,
        expected_status: str | None = None,
    ) -> tuple[ShoppingItem, bool]:
        """Flip open and bought atomically.

        When expected_status is supplied, a stale tap is a no-op. This makes a
        duplicated Telegram callback safe: the second delivery observes the new
        status and returns unchanged instead of flipping the item back.
        """

        if expected_status not in {None, "open", "bought"}:
            raise StoreError("expected_status must be open or bought")
        async with self._db.transaction() as connection:
            item = await _fetch_shopping(connection, item_id)
            if item is None or item.household_id != household_id:
                raise ShoppingItemNotFound("shopping item not found")
            if expected_status is not None and item.status != expected_status:
                return item, False
            if item.status == "open":
                await connection.execute(
                    "UPDATE shopping_items SET status = 'bought', bought_at = ? WHERE id = ?",
                    (to_iso(now), item_id),
                )
            elif item.status == "bought":
                await connection.execute(
                    "UPDATE shopping_items SET status = 'open', bought_at = NULL WHERE id = ?",
                    (item_id,),
                )
            else:
                return item, False
            updated = await _fetch_shopping(connection, item_id)
            if updated is None:
                raise ShoppingItemNotFound("shopping item disappeared")
            return updated, True

    async def move_bought_to_pantry(
        self,
        household_id: str,
        now: datetime,
        *,
        location: str | None = None,
    ) -> list[MoveResult]:
        """Move every bought item into the pantry in one transaction."""

        if location is not None and location not in LOCATIONS:
            raise StoreError("location must be fridge, freezer, or pantry")
        async with self._db.transaction() as connection:
            cursor = await connection.execute(
                """
                SELECT * FROM shopping_items
                WHERE household_id = ? AND status = 'bought'
                ORDER BY category ASC, lower(name) ASC
                """,
                (household_id,),
            )
            items = [_shopping_item(row) for row in await cursor.fetchall()]
            results: list[MoveResult] = []
            for item in items:
                pantry_id = uuid4().hex
                pantry_location = location or default_location(item.category)
                await connection.execute(
                    """
                    INSERT INTO pantry_items(
                        id, household_id, name, quantity, unit, category, location,
                        expires_on, barcode, created_at, consumed_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, NULL, NULL, ?, NULL)
                    """,
                    (
                        pantry_id,
                        household_id,
                        item.name,
                        item.quantity,
                        item.unit,
                        item.category,
                        pantry_location,
                        to_iso(now),
                    ),
                )
                await connection.execute(
                    """
                    UPDATE shopping_items
                    SET status = 'removed', pantry_item_id = ?, bought_at = COALESCE(bought_at, ?)
                    WHERE id = ?
                    """,
                    (pantry_id, to_iso(now), item.id),
                )
                pantry_item = await _fetch_pantry(connection, pantry_id)
                shopping_item = await _fetch_shopping(connection, item.id)
                if pantry_item is None or shopping_item is None:
                    raise StoreError("pantry transfer failed")
                results.append(MoveResult(shopping_item=shopping_item, pantry_item=pantry_item))
            return results

    async def clear_bought(self, household_id: str, now: datetime) -> int:
        async with self._db.transaction() as connection:
            cursor = await connection.execute(
                """
                UPDATE shopping_items
                SET status = 'removed', bought_at = COALESCE(bought_at, ?)
                WHERE household_id = ? AND status = 'bought'
                """,
                (to_iso(now), household_id),
            )
            return int(cursor.rowcount or 0)

    async def counts(self, household_id: str) -> ShoppingCounts:
        async with self._db.connect() as connection:
            cursor = await connection.execute(
                """
                SELECT
                    SUM(CASE WHEN status = 'open' THEN 1 ELSE 0 END) AS open_items,
                    SUM(CASE WHEN status = 'bought' THEN 1 ELSE 0 END) AS bought_items
                FROM shopping_items
                WHERE household_id = ?
                """,
                (household_id,),
            )
            row = await cursor.fetchone()
        return ShoppingCounts(
            open_items=int(row["open_items"] or 0),
            bought_items=int(row["bought_items"] or 0),
        )


class PantryStore:
    """Pantry, fridge, and freezer inventory with expiry queries."""

    def __init__(self, database: Database) -> None:
        self._db = database

    async def add_item(
        self,
        household_id: str,
        name: str,
        quantity: float,
        unit: str,
        category: str,
        location: str,
        expires_on: date | None,
        barcode: str | None,
        now: datetime,
    ) -> PantryItem:
        cleaned_name = _clean_name(name)
        amount = _validate_quantity(quantity)
        if location not in LOCATIONS:
            raise StoreError("location must be fridge, freezer, or pantry")
        item_id = uuid4().hex
        async with self._db.transaction() as connection:
            await connection.execute(
                """
                INSERT INTO pantry_items(
                    id, household_id, name, quantity, unit, category, location,
                    expires_on, barcode, created_at, consumed_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, NULL)
                """,
                (
                    item_id,
                    household_id,
                    cleaned_name,
                    amount,
                    normalize_unit(unit),
                    normalize_category(category, cleaned_name),
                    location,
                    to_day(expires_on) if expires_on else None,
                    barcode,
                    to_iso(now),
                ),
            )
            item = await _fetch_pantry(connection, item_id)
            if item is None:
                raise StoreError("pantry item could not be stored")
            return item

    async def get_item(self, item_id: str, household_id: str | None = None) -> PantryItem | None:
        async with self._db.connect() as connection:
            item = await _fetch_pantry(connection, item_id)
            if item is None:
                return None
            if household_id is not None and item.household_id != household_id:
                return None
            return item

    async def list_active(
        self,
        household_id: str,
        *,
        location: str | None = None,
        category: str | None = None,
    ) -> list[PantryItem]:
        filters = ["household_id = ?", "consumed_at IS NULL"]
        values: list[object] = [household_id]
        if location is not None:
            filters.append("location = ?")
            values.append(location)
        if category is not None:
            filters.append("category = ?")
            values.append(category)
        query = (
            "SELECT * FROM pantry_items WHERE "
            + " AND ".join(filters)
            + " ORDER BY location ASC, expires_on IS NULL, expires_on ASC, lower(name) ASC"
        )
        async with self._db.connect() as connection:
            cursor = await connection.execute(query, tuple(values))
            return [_pantry_item(row) for row in await cursor.fetchall()]

    async def expiring_within(
        self, household_id: str, days: int, today: date
    ) -> list[PantryItem]:
        if days < 0:
            raise StoreError("days must not be negative")
        limit = (today + timedelta(days=days)).isoformat()
        async with self._db.connect() as connection:
            cursor = await connection.execute(
                """
                SELECT * FROM pantry_items
                WHERE household_id = ?
                  AND consumed_at IS NULL
                  AND expires_on IS NOT NULL
                  AND expires_on <= ?
                ORDER BY expires_on ASC, lower(name) ASC
                """,
                (household_id, limit),
            )
            return [_pantry_item(row) for row in await cursor.fetchall()]

    async def extend_expiry(
        self,
        item_id: str,
        household_id: str,
        days: int,
        today: date,
    ) -> PantryItem:
        if not 1 <= days <= 90:
            raise StoreError("extension must be between 1 and 90 days")
        async with self._db.transaction() as connection:
            item = await _fetch_pantry(connection, item_id)
            if item is None or item.household_id != household_id:
                raise PantryItemNotFound("pantry item not found")
            base = item.expires_on or today
            if base < today:
                base = today
            try:
                extended = base + timedelta(days=days)
            except OverflowError:
                raise StoreError("expiry date cannot be moved past 9999-12-31") from None
            await connection.execute(
                "UPDATE pantry_items SET expires_on = ? WHERE id = ?",
                (extended.isoformat(), item_id),
            )
            updated = await _fetch_pantry(connection, item_id)
            if updated is None:
                raise PantryItemNotFound("pantry item disappeared")
            return updated

    async def consume(
        self,
        item_id: str,
        household_id: str,
        quantity: float,
        now: datetime,
    ) -> PantryItem:
        amount = _validate_quantity(quantity)
        async with self._db.transaction() as connection:
            item = await _fetch_pantry(connection, item_id)
            if item is None or item.household_id != household_id:
                raise PantryItemNotFound("pantry item not found")
            if item.consumed_at is not None:
                return item
            remaining = round(item.quantity - amount, 3)
            if remaining <= 0:
                await connection.execute(
                    "UPDATE pantry_items SET consumed_at = ? WHERE id = ?",
                    (to_iso(now), item_id),
                )
            else:
                await connection.execute(
                    "UPDATE pantry_items SET quantity = ? WHERE id = ?",
                    (remaining, item_id),
                )
            updated = await _fetch_pantry(connection, item_id)
            if updated is None:
                raise PantryItemNotFound("pantry item disappeared")
            return updated

    async def find_active_by_name(self, household_id: str, name: str) -> PantryItem | None:
        async with self._db.connect() as connection:
            cursor = await connection.execute(
                """
                SELECT * FROM pantry_items
                WHERE household_id = ?
                  AND consumed_at IS NULL
                  AND lower(name) = lower(?)
                ORDER BY expires_on IS NULL, expires_on ASC, created_at ASC
                LIMIT 1
                """,
                (household_id, name.strip()),
            )
            row = await cursor.fetchone()
            return _pantry_item(row) if row is not None else None

    async def inventory_summary(
        self, household_id: str, today: date, window_days: int
    ) -> InventorySummary:
        limit = (today + timedelta(days=window_days)).isoformat()
        async with self._db.connect() as connection:
            cursor = await connection.execute(
                """
                SELECT location, category, COUNT(*) AS amount
                FROM pantry_items
                WHERE household_id = ? AND consumed_at IS NULL
                GROUP BY location, category
                """,
                (household_id,),
            )
            rows = await cursor.fetchall()
            by_location: dict[str, int] = {}
            by_category: dict[str, int] = {}
            total = 0
            for row in rows:
                amount = int(row["amount"])
                total += amount
                by_location[row["location"]] = by_location.get(row["location"], 0) + amount
                by_category[row["category"]] = by_category.get(row["category"], 0) + amount
            expiring_cursor = await connection.execute(
                """
                SELECT COUNT(*) AS amount FROM pantry_items
                WHERE household_id = ?
                  AND consumed_at IS NULL
                  AND expires_on IS NOT NULL
                  AND expires_on <= ?
                """,
                (household_id, limit),
            )
            expiring_row = await expiring_cursor.fetchone()
            consumed_cursor = await connection.execute(
                """
                SELECT COUNT(*) AS amount FROM pantry_items
                WHERE household_id = ? AND consumed_at IS NOT NULL
                """,
                (household_id,),
            )
            consumed_row = await consumed_cursor.fetchone()
        return InventorySummary(
            total_items=total,
            by_category=by_category,
            by_location=by_location,
            expiring_items=int(expiring_row["amount"] or 0),
            consumed_items=int(consumed_row["amount"] or 0),
        )


class BarcodeCache:
    """Persistent barcode-to-product mapping filled on successful scans."""

    def __init__(self, database: Database) -> None:
        self._db = database

    async def get(self, barcode: str) -> BarcodeEntry | None:
        async with self._db.connect() as connection:
            cursor = await connection.execute(
                "SELECT * FROM barcode_cache WHERE barcode = ?", (barcode,)
            )
            row = await cursor.fetchone()
            if row is None:
                return None
            return BarcodeEntry(
                barcode=row["barcode"],
                name=row["name"],
                brand=row["brand"],
                category=row["category"],
                updated_at=from_iso(row["updated_at"]),
            )

    async def upsert(
        self,
        barcode: str,
        name: str,
        brand: str | None,
        category: str,
        now: datetime,
    ) -> BarcodeEntry:
        cleaned_code = (barcode or "").strip()
        cleaned_name = _clean_name(name)
        if not cleaned_code:
            raise StoreError("barcode must not be empty")
        async with self._db.transaction() as connection:
            await connection.execute(
                """
                INSERT INTO barcode_cache(barcode, name, brand, category, updated_at)
                VALUES (?, ?, ?, ?, ?)
                ON CONFLICT(barcode) DO UPDATE SET
                    name = excluded.name,
                    brand = excluded.brand,
                    category = excluded.category,
                    updated_at = excluded.updated_at
                """,
                (
                    cleaned_code,
                    cleaned_name,
                    brand,
                    normalize_category(category, cleaned_name),
                    to_iso(now),
                ),
            )
            cursor = await connection.execute(
                "SELECT * FROM barcode_cache WHERE barcode = ?", (cleaned_code,)
            )
            row = await cursor.fetchone()
            if row is None:
                raise StoreError("barcode entry could not be stored")
            return BarcodeEntry(
                barcode=row["barcode"],
                name=row["name"],
                brand=row["brand"],
                category=row["category"],
                updated_at=from_iso(row["updated_at"]),
            )

    async def delete(self, barcode: str) -> None:
        async with self._db.transaction() as connection:
            await connection.execute("DELETE FROM barcode_cache WHERE barcode = ?", (barcode,))


class GroupMessageStore:
    """Pinned bot messages (the live checklist) per household and kind."""

    def __init__(self, database: Database) -> None:
        self._db = database

    async def set_message(
        self,
        household_id: str,
        chat_id: int,
        message_id: int,
        kind: str,
        now: datetime,
    ) -> GroupMessage:
        if not kind:
            raise StoreError("kind must not be empty")
        async with self._db.transaction() as connection:
            await connection.execute(
                """
                INSERT INTO group_messages(household_id, chat_id, message_id, kind, updated_at)
                VALUES (?, ?, ?, ?, ?)
                ON CONFLICT(household_id, kind) DO UPDATE SET
                    chat_id = excluded.chat_id,
                    message_id = excluded.message_id,
                    updated_at = excluded.updated_at
                """,
                (household_id, chat_id, message_id, kind, to_iso(now)),
            )
        return GroupMessage(
            household_id=household_id,
            chat_id=chat_id,
            message_id=message_id,
            kind=kind,
            updated_at=now,
        )

    async def get_message(self, household_id: str, kind: str) -> GroupMessage | None:
        async with self._db.connect() as connection:
            cursor = await connection.execute(
                "SELECT * FROM group_messages WHERE household_id = ? AND kind = ?",
                (household_id, kind),
            )
            row = await cursor.fetchone()
            if row is None:
                return None
            return GroupMessage(
                household_id=row["household_id"],
                chat_id=int(row["chat_id"]),
                message_id=int(row["message_id"]),
                kind=row["kind"],
                updated_at=from_iso(row["updated_at"]),
            )

    async def latest_chat_id(self, household_id: str) -> int | None:
        async with self._db.connect() as connection:
            cursor = await connection.execute(
                """
                SELECT chat_id FROM group_messages
                WHERE household_id = ?
                ORDER BY updated_at DESC
                LIMIT 1
                """,
                (household_id,),
            )
            row = await cursor.fetchone()
            return int(row["chat_id"]) if row is not None else None


class ActionLogStore:
    """Audit trail and per-day idempotency ledger for scheduled alerts."""

    def __init__(self, database: Database) -> None:
        self._db = database

    async def log(
        self,
        household_id: str,
        user_id: int,
        action: str,
        payload: dict,
        now: datetime,
    ) -> int:
        serialized = json.dumps(payload, sort_keys=True, ensure_ascii=False)
        async with self._db.transaction() as connection:
            cursor = await connection.execute(
                """
                INSERT INTO action_log(household_id, user_id, action, payload_json, created_at)
                VALUES (?, ?, ?, ?, ?)
                """,
                (household_id, user_id, action, serialized, to_iso(now)),
            )
            return int(cursor.lastrowid or 0)

    async def claim(
        self,
        key: str,
        household_id: str,
        action: str,
        now: datetime,
    ) -> bool:
        """Atomically acquire a dedupe key. Returns False when it was already claimed."""

        cleaned = (key or "").strip()
        if not cleaned:
            raise StoreError("dedupe key must not be empty")
        async with self._db.transaction() as connection:
            cursor = await connection.execute(
                """
                INSERT INTO job_dedupe(key, household_id, action, created_at)
                VALUES (?, ?, ?, ?)
                ON CONFLICT(key) DO NOTHING
                """,
                (cleaned, household_id, action, to_iso(now)),
            )
            return int(cursor.rowcount or 0) > 0

    async def release(self, key: str) -> None:
        """Release a claim so the next run can retry the same action."""

        async with self._db.transaction() as connection:
            await connection.execute("DELETE FROM job_dedupe WHERE key = ?", (key,))

    async def recent(
        self, household_id: str, *, action: str | None = None, limit: int = 20
    ) -> list[ActionLogEntry]:
        bounded = max(1, min(limit, 100))
        query = "SELECT * FROM action_log WHERE household_id = ?"
        values: list[object] = [household_id]
        if action is not None:
            query += " AND action = ?"
            values.append(action)
        query += " ORDER BY id DESC LIMIT ?"
        values.append(bounded)
        async with self._db.connect() as connection:
            cursor = await connection.execute(query, tuple(values))
            entries = []
            for row in await cursor.fetchall():
                try:
                    payload = json.loads(row["payload_json"])
                except (TypeError, ValueError):
                    payload = {}
                entries.append(
                    ActionLogEntry(
                        id=int(row["id"]),
                        household_id=row["household_id"],
                        user_id=int(row["user_id"]),
                        action=row["action"],
                        payload=payload if isinstance(payload, dict) else {},
                        created_at=from_iso(row["created_at"]),
                    )
                )
            return entries
