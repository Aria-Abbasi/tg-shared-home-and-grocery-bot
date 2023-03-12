"""Daily expiry job and expiry-card actions."""

from __future__ import annotations

from dataclasses import replace
from datetime import UTC, date, datetime, timedelta

from aiogram.exceptions import TelegramAPIError
from aiogram.methods import EditMessageText, SendMessage

from bot.callbacks import ExpiryCB
from bot.services import build_services
from scheduler.expiry_alerts import ExpiryAlertJob
from tests.conftest import NOW, USER_ID, callback_update, make_callback, make_message

TODAY = date(2025, 3, 10)


async def test_job_alerts_only_within_window(services, household, bot, session) -> None:
    within = await services.pantry.add_item(
        household.id, "Yogurt", 2, "pcs", "dairy", "fridge", TODAY + timedelta(days=2), None, NOW
    )
    expired = await services.pantry.add_item(
        household.id, "Bread", 1, "pcs", "bakery", "pantry", TODAY - timedelta(days=1), None, NOW
    )
    outside = await services.pantry.add_item(
        household.id, "Fish", 1, "kg", "meat", "freezer", TODAY + timedelta(days=5), None, NOW
    )
    await services.pantry.add_item(
        household.id, "Rice", 1, "kg", "pantry", "pantry", None, None, NOW
    )

    job = ExpiryAlertJob(services, bot)
    sent = await job.run(now=NOW)

    assert sent == 2
    texts = session.sent_texts()
    assert len(texts) == 2
    combined = "\n".join(texts)
    assert within.name in combined
    assert expired.name in combined
    assert outside.name not in combined
    sends = session.of_type(SendMessage)
    assert all(message.chat_id == USER_ID for message in sends)
    buttons = [
        button.callback_data
        for message in sends
        for row in message.reply_markup.inline_keyboard
        for button in row
    ]
    assert any(data.startswith("expiry:consume:") for data in buttons)
    assert any(data.startswith("expiry:extend:") for data in buttons)
    assert any(data.startswith("expiry:restock:") for data in buttons)
    logged = await services.action_log.recent(household.id, action="expiry_alert")
    assert len(logged) == 2


async def test_job_is_idempotent_same_day_and_runs_next_day(
    services, household, bot, session
) -> None:
    await services.pantry.add_item(
        household.id, "Yogurt", 1, "pcs", "dairy", "fridge", TODAY + timedelta(days=1), None, NOW
    )
    job = ExpiryAlertJob(services, bot)
    assert await job.run(now=NOW) == 1
    assert await job.run(now=NOW) == 0
    assert len(session.sent_texts()) == 1

    tomorrow = NOW + timedelta(days=1)
    assert await job.run(now=tomorrow) == 1
    assert len(session.sent_texts()) == 2
    logged = await services.action_log.recent(household.id, action="expiry_alert")
    assert len(logged) == 2


async def test_expiry_buttons_consume_extend_and_restock(services, household, bot, session) -> None:
    consumed_item = await services.pantry.add_item(
        household.id, "Yogurt", 2, "pcs", "dairy", "fridge", TODAY, None, NOW
    )
    extended_item = await services.pantry.add_item(
        household.id, "Chicken", 1, "kg", "meat", "freezer", TODAY + timedelta(days=1), None, NOW
    )
    job = ExpiryAlertJob(services, bot)
    assert await job.run(now=NOW) == 2
    assert len(session.of_type(SendMessage)) == 2

    consume_data = ExpiryCB(action="consume", item_id=consumed_item.id).pack()
    await _feed_callback(services, bot, consume_data, 700)
    consumed = await services.pantry.get_item(consumed_item.id, household.id)
    assert consumed is not None
    assert consumed.is_consumed is True
    edits = session.of_type(EditMessageText)
    assert edits[-1].text.endswith("✅ Marked as consumed.")
    assert len(edits[-1].reply_markup.inline_keyboard) == 0

    extend_data = ExpiryCB(action="extend", item_id=extended_item.id).pack()
    await _feed_callback(services, bot, extend_data, 701)
    extended = await services.pantry.get_item(extended_item.id, household.id)
    assert extended is not None
    assert extended.expires_on == TODAY + timedelta(days=4)
    assert session.edited_texts()[-1].count("expires") == 1

    restock_data = ExpiryCB(action="restock", item_id=extended_item.id).pack()
    await _feed_callback(services, bot, restock_data, 702)
    open_items = await services.shopping.list_active(household.id)
    assert [(item.name, item.status) for item in open_items] == [("Chicken", "open")]
    assert session.edited_texts()[-1].endswith("🛒 Added to the shopping list.")


async def test_job_dedupe_key_uses_household_timezone(
    settings, database, clock, household, bot, session
) -> None:
    local_settings = replace(settings, timezone="Pacific/Kiritimati")
    local_services = build_services(local_settings, database, clock=clock)
    item = await local_services.pantry.add_item(
        household.id, "Milk", 1, "l", "dairy", "fridge", date(2025, 3, 11), None, NOW
    )
    job = ExpiryAlertJob(local_services, bot)

    first_run = datetime(2025, 3, 10, 9, 0, tzinfo=UTC)
    second_run = datetime(2025, 3, 10, 10, 0, tzinfo=UTC)
    assert first_run.date() == second_run.date()
    assert await job.run(now=first_run) == 1
    assert await job.run(now=second_run) == 1

    async with database.connect() as connection:
        cursor = await connection.execute("SELECT key FROM job_dedupe ORDER BY key")
        keys = [row["key"] for row in await cursor.fetchall()]
    assert keys == [
        f"expiry-alert:{item.id}:2025-03-10",
        f"expiry-alert:{item.id}:2025-03-11",
    ]
    assert len(session.sent_texts()) == 2


async def test_failed_expiry_send_is_released_and_retried(
    services, household, bot, session, monkeypatch
) -> None:
    await services.pantry.add_item(
        household.id, "Yogurt", 1, "pcs", "dairy", "fridge", TODAY, None, NOW
    )
    job = ExpiryAlertJob(services, bot)
    original = bot.send_message
    failures = {"remaining": 1}

    async def flaky_send(*args, **kwargs):
        if failures["remaining"]:
            failures["remaining"] -= 1
            raise TelegramAPIError(SendMessage(chat_id=USER_ID, text="x"), "send failed")
        return await original(*args, **kwargs)

    monkeypatch.setattr(bot, "send_message", flaky_send)
    assert await job.run(now=NOW) == 0
    assert await services.action_log.recent(household.id, action="expiry_alert") == []
    assert await job.run(now=NOW) == 1
    assert len(session.sent_texts()) == 1
    assert len(await services.action_log.recent(household.id, action="expiry_alert")) == 1


async def _feed_callback(services, bot, data: str, message_id: int) -> None:
    from bot.factory import create_dispatcher

    dispatcher = create_dispatcher(services)
    update = callback_update(
        make_callback(
            data,
            message=make_message("expiry card", message_id=message_id),
            callback_id=f"expiry-{message_id}",
        )
    )
    await dispatcher.feed_update(bot, update)
