"""Repository behaviour: WAL, migrations, atomic transfers, and expiry math."""

from __future__ import annotations

import asyncio
from datetime import date, timedelta

import aiosqlite
import pytest

from db.pantry_store import (
    InvalidQuantityError,
    PantryItemNotFound,
    ShoppingItemNotFound,
    StoreError,
)
from tests.conftest import NOW, USER_ID


async def test_wal_pragmas_and_migrations_are_idempotent(database, household) -> None:
    await database.initialize()
    await database.initialize()
    async with database.connect() as connection:
        journal = (await (await connection.execute("PRAGMA journal_mode")).fetchone())[0]
        foreign_keys = (await (await connection.execute("PRAGMA foreign_keys")).fetchone())[0]
        busy_timeout = (await (await connection.execute("PRAGMA busy_timeout")).fetchone())[0]
        synchronous = (await (await connection.execute("PRAGMA synchronous")).fetchone())[0]
        cursor = await connection.execute("SELECT version FROM schema_migrations ORDER BY version")
        versions = [row["version"] for row in await cursor.fetchall()]
    assert journal == "wal"
    assert foreign_keys == 1
    assert busy_timeout == 5000
    assert synchronous == 1
    assert versions == [1, 2, 3]


async def test_household_membership_is_idempotent(services, household) -> None:
    again = await services.households.get_or_create_default("A different title", NOW)
    assert again.id == household.id
    assert again.title == "Test Home"
    assert len(await services.households.list_households()) == 1

    member = await services.households.add_member(household.id, USER_ID, role="member", now=NOW)
    assert member.role == "owner"
    assert len(await services.households.members(household.id)) == 1
    assert await services.households.member_ids(household.id) == [USER_ID]


async def test_quantity_validation_and_database_checks(services, household) -> None:
    with pytest.raises(InvalidQuantityError):
        await services.shopping.add_item(household.id, "milk", 0, "l", "dairy", USER_ID, NOW)
    with pytest.raises(InvalidQuantityError):
        await services.pantry.add_item(
            household.id, "milk", -1, "l", "dairy", "fridge", None, None, NOW
        )
    with pytest.raises(aiosqlite.IntegrityError):
        async with services.database.transaction() as connection:
            await connection.execute(
                """
                INSERT INTO shopping_items(
                    id, household_id, name, quantity, unit, category,
                    status, added_by, created_at
                ) VALUES ('bad', ?, 'milk', 0, 'l', 'dairy', 'open', ?, ?)
                """,
                (household.id, USER_ID, NOW.isoformat()),
            )
    with pytest.raises(ShoppingItemNotFound):
        await services.shopping.toggle_item("missing", household.id, NOW)


async def test_toggle_is_atomic_and_idempotent_under_concurrency(services, household) -> None:
    item = await services.shopping.add_item(
        household.id, "Milk", 2, "l", "dairy", USER_ID, NOW
    )
    results = await asyncio.gather(
        *[
            services.shopping.toggle_item(
                item.id,
                household.id,
                NOW,
                expected_status="open",
            )
            for _ in range(5)
        ]
    )
    assert sum(1 for _, changed in results if changed) == 1
    updated = await services.shopping.get_item(item.id, household.id)
    assert updated is not None
    assert updated.status == "bought"
    assert updated.bought_at == NOW
    bought = await services.shopping.counts(household.id)
    assert bought.open_items == 0
    assert bought.bought_items == 1

    reopened, changed = await services.shopping.toggle_item(
        item.id,
        household.id,
        NOW,
        expected_status="bought",
    )
    assert changed is True
    assert reopened.status == "open"
    assert reopened.bought_at is None


async def test_bought_items_move_to_pantry_atomically(services, household) -> None:
    milk = await services.shopping.add_item(
        household.id, "Milk", 2, "l", "dairy", USER_ID, NOW
    )
    chicken = await services.shopping.add_item(
        household.id, "Chicken", 1, "kg", "meat", USER_ID, NOW
    )
    for item in (milk, chicken):
        await services.shopping.toggle_item(
            item.id, household.id, NOW, expected_status="open"
        )

    moved = await services.shopping.move_bought_to_pantry(household.id, NOW)
    assert len(moved) == 2
    assert {result.pantry_item.name for result in moved} == {"Milk", "Chicken"}
    assert {result.pantry_item.location for result in moved} == {"fridge"}

    stored = await services.shopping.get_item(milk.id, household.id)
    assert stored is not None
    assert stored.status == "removed"
    assert stored.pantry_item_id is not None
    pantry_item = await services.pantry.get_item(stored.pantry_item_id, household.id)
    assert pantry_item is not None
    assert pantry_item.name == "Milk"
    assert pantry_item.quantity == 2

    counts = await services.shopping.counts(household.id)
    assert counts.open_items == 0
    assert counts.bought_items == 0
    summary = await services.pantry.inventory_summary(household.id, NOW.date(), 3)
    assert summary.total_items == 2
    assert summary.by_location == {"fridge": 2}


async def test_expiry_window_extend_and_consume(services, household) -> None:
    today = date(2025, 3, 10)
    yogurt = await services.pantry.add_item(
        household.id, "Yogurt", 4, "pcs", "dairy", "fridge", today, None, NOW
    )
    await services.pantry.add_item(
        household.id, "Chicken", 1, "kg", "meat", "freezer", today + timedelta(days=3), None, NOW
    )
    fish = await services.pantry.add_item(
        household.id, "Fish", 1, "kg", "meat", "freezer", today + timedelta(days=4), None, NOW
    )
    bread = await services.pantry.add_item(
        household.id, "Bread", 1, "pcs", "bakery", "pantry", today - timedelta(days=1), None, NOW
    )

    expiring = await services.pantry.expiring_within(household.id, 3, today)
    assert [item.name for item in expiring] == ["Bread", "Yogurt", "Chicken"]
    assert fish.id not in {item.id for item in expiring}

    extended = await services.pantry.extend_expiry(fish.id, household.id, 3, today)
    assert extended.expires_on == today + timedelta(days=7)
    assert (await services.pantry.expiring_within(household.id, 3, today)) == expiring

    extended_bread = await services.pantry.extend_expiry(bread.id, household.id, 3, today)
    assert extended_bread.expires_on == today + timedelta(days=3)

    maxed = await services.pantry.add_item(
        household.id, "Maxed", 1, "pcs", "other", "pantry", date(9999, 12, 31), None, NOW
    )
    with pytest.raises(StoreError):
        await services.pantry.extend_expiry(maxed.id, household.id, 3, today)

    partial = await services.pantry.consume(yogurt.id, household.id, 1, NOW)
    assert partial.quantity == 3
    assert partial.is_consumed is False
    finished = await services.pantry.consume(yogurt.id, household.id, 3, NOW)
    assert finished.is_consumed is True
    assert await services.pantry.find_active_by_name(household.id, "yogurt") is None
    with pytest.raises(PantryItemNotFound):
        await services.pantry.consume("missing", household.id, 1, NOW)

    summary = await services.pantry.inventory_summary(household.id, today, 3)
    assert summary.total_items == 4
    assert summary.consumed_items == 1
    assert summary.expiring_items == 2


async def test_job_dedupe_claims_are_idempotent_and_releasable(services, household) -> None:
    key = "expiry-alert:item-1:2025-03-10"
    first = await services.action_log.claim(key, household.id, "expiry_alert", NOW)
    duplicate = await services.action_log.claim(key, household.id, "expiry_alert", NOW)
    other_item = await services.action_log.claim(
        "expiry-alert:item-2:2025-03-10", household.id, "expiry_alert", NOW
    )
    next_day = await services.action_log.claim(
        "expiry-alert:item-1:2025-03-11", household.id, "expiry_alert", NOW + timedelta(days=1)
    )
    await services.action_log.release(key)
    reclaimed = await services.action_log.claim(key, household.id, "expiry_alert", NOW)
    assert first is True
    assert duplicate is False
    assert other_item is True
    assert next_day is True
    assert reclaimed is True
