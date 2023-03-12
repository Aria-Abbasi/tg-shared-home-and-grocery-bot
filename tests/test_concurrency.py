"""Duplicate-callback regressions: every claim happens before the first write."""

from __future__ import annotations

import asyncio
from datetime import date

from aiogram.methods import SendMessage

from bot.callbacks import ConfirmCB, FlowCB
from tests.conftest import (
    NOW,
    callback_update,
    make_callback,
    make_message,
    message_update,
)


async def feed(dispatcher, bot, text: str) -> None:
    await dispatcher.feed_update(bot, message_update(make_message(text)))


async def press(
    dispatcher,
    bot,
    data: str,
    *,
    message_id: int = 700,
    callback_id: str = "cb",
) -> None:
    await dispatcher.feed_update(
        bot,
        callback_update(
            make_callback(
                data,
                message=make_message("prompt", message_id=message_id),
                callback_id=callback_id,
            )
        ),
    )


def button_data(session, prefix: str) -> str:
    for sent in reversed(session.of_type(SendMessage)):
        if sent.reply_markup is None:
            continue
        for row in sent.reply_markup.inline_keyboard:
            for button in row:
                data = button.callback_data or ""
                if data.startswith(prefix):
                    return data
    raise AssertionError(f"no button with prefix {prefix}")


async def test_concurrent_preview_apply_writes_once(
    dispatcher, bot, session, services, household
) -> None:
    await feed(dispatcher, bot, "/add milk and eggs ran out")
    apply_data = button_data(session, "add:apply:")
    callbacks = [
        make_callback(
            apply_data,
            message=make_message("preview", message_id=710),
            callback_id=f"apply-{index}",
        )
        for index in range(2)
    ]
    await asyncio.gather(
        *[dispatcher.feed_update(bot, callback_update(callback)) for callback in callbacks]
    )

    names = sorted(item.name for item in await services.shopping.list_active(household.id))
    assert names == ["eggs", "milk"]
    answers = [answer.text or "" for answer in session.callbacks_answered()]
    assert answers.count("Applied") == 1
    assert sum("expired" in text.lower() for text in answers) == 1


async def test_concurrent_manual_confirm_writes_once(
    dispatcher, bot, session, services, household
) -> None:
    await feed(dispatcher, bot, "/add")
    await feed(dispatcher, bot, "Rice")
    await feed(dispatcher, bot, "2")
    await press(dispatcher, bot, FlowCB(step="category", value="pantry").pack(), callback_id="cat")
    await press(dispatcher, bot, FlowCB(step="location", value="pantry").pack(), callback_id="loc")
    await feed(dispatcher, bot, "skip")

    confirm_data = ConfirmCB(action="yes").pack()
    callbacks = [
        make_callback(
            confirm_data,
            message=make_message("confirm", message_id=720),
            callback_id=f"confirm-{index}",
        )
        for index in range(3)
    ]
    await asyncio.gather(
        *[dispatcher.feed_update(bot, callback_update(callback)) for callback in callbacks]
    )

    items = await services.pantry.list_active(household.id)
    assert [item.name for item in items] == ["Rice"]
    assert len(items) == 1
    answers = [answer.text or "" for answer in session.callbacks_answered()]
    assert answers.count("Added to the pantry") == 1


async def test_concurrent_expiry_restock_writes_once(
    dispatcher, bot, session, services, household
) -> None:
    await services.pantry.add_item(
        household.id, "Milk", 2, "l", "dairy", "fridge", date(2025, 3, 10), None, NOW
    )
    await feed(dispatcher, bot, "/expiring")
    restock_data = button_data(session, "expiry:restock:")
    callbacks = [
        make_callback(
            restock_data,
            message=make_message("expiry card", message_id=730),
            callback_id=f"restock-{index}",
        )
        for index in range(2)
    ]
    await asyncio.gather(
        *[dispatcher.feed_update(bot, callback_update(callback)) for callback in callbacks]
    )

    open_items = await services.shopping.list_active(household.id)
    assert [item.name for item in open_items] == ["Milk"]
    assert len(open_items) == 1
    answers = [answer.text or "" for answer in session.callbacks_answered()]
    assert "Added to the shopping list" in answers
    assert "Already added to the shopping list today." in answers
