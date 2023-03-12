"""Live checklist behaviour driven through the production dispatcher."""

from __future__ import annotations

from aiogram.methods import AnswerCallbackQuery, DeleteMessage, EditMessageText, SendMessage
from aiogram.types import Chat

from bot.callbacks import ClearConfirmCB, ShopCB
from tests.conftest import (
    CHAT_ID,
    NOW,
    OTHER_USER,
    USER_ID,
    callback_update,
    make_callback,
    make_message,
    message_update,
)

CHECKLIST_ID = 501


async def open_checklist(dispatcher, bot) -> None:
    await dispatcher.feed_update(bot, message_update(make_message("/list")))


def checklist_callback(data: str, *, message_id: int = CHECKLIST_ID, callback_id: str = "cb-1"):
    return make_callback(
        data,
        message=make_message("checklist", message_id=message_id),
        callback_id=callback_id,
    )


async def test_list_renders_grouped_escaped_checklist(
    dispatcher, bot, session, services, household
) -> None:
    await services.shopping.add_item(
        household.id, "<Milk & co>", 2, "l", "dairy", USER_ID, NOW
    )
    await services.shopping.add_item(
        household.id, "Tomatoes", 3, "pcs", "produce", USER_ID, NOW
    )

    await open_checklist(dispatcher, bot)

    texts = session.sent_texts()
    assert len(texts) == 1
    text = texts[0]
    assert "Shared shopping list" in text
    assert "Dairy and eggs" in text
    assert "Produce" in text
    assert "&lt;Milk &amp; co&gt;" in text
    assert "3 × Tomatoes" in text

    stored = await services.group_messages.get_message(household.id, "checklist")
    assert stored is not None
    assert stored.chat_id == CHAT_ID
    assert stored.message_id == CHECKLIST_ID

    sent = session.of_type(SendMessage)[0]
    assert sent.reply_markup is not None
    buttons = [
        button.callback_data
        for row in sent.reply_markup.inline_keyboard
        for button in row
    ]
    assert any(data and data.startswith("shop:toggle:") for data in buttons)
    assert all(data for data in buttons)

    group = Chat(id=-100123, type="group", title="Home")
    await dispatcher.feed_update(bot, message_update(make_message("/list", chat=group)))
    deletes = session.of_type(DeleteMessage)
    assert len(deletes) == 1
    assert deletes[0].chat_id == CHAT_ID
    assert deletes[0].message_id == CHECKLIST_ID
    moved = await services.group_messages.get_message(household.id, "checklist")
    assert moved is not None
    assert moved.chat_id == group.id
    assert len(session.sent_texts()) == 2


async def test_toggle_edits_message_in_place_and_double_tap_is_safe(
    dispatcher, bot, session, services, household
) -> None:
    item = await services.shopping.add_item(
        household.id, "Milk", 2, "l", "dairy", USER_ID, NOW
    )
    await open_checklist(dispatcher, bot)
    data = ShopCB(action="toggle", item_id=item.id, state="open").pack()

    await dispatcher.feed_update(bot, callback_update(checklist_callback(data)))
    assert len(session.of_type(SendMessage)) == 1
    edits = session.of_type(EditMessageText)
    assert len(edits) == 1
    assert "✅" in edits[0].text
    assert edits[0].chat_id == CHAT_ID
    assert edits[0].message_id == CHECKLIST_ID
    answers = session.callbacks_answered()
    assert len(answers) == 1
    assert answers[0].text == "Marked as bought"

    updated = await services.shopping.get_item(item.id, household.id)
    assert updated is not None
    assert updated.status == "bought"
    first_bought_at = updated.bought_at
    assert first_bought_at == NOW

    await dispatcher.feed_update(
        bot,
        callback_update(checklist_callback(data, callback_id="cb-2")),
    )
    assert len(session.of_type(SendMessage)) == 1
    assert len(session.of_type(EditMessageText)) == 2
    answers = session.callbacks_answered()
    assert answers[-1].text == "Already up to date"
    assert isinstance(answers[-1], AnswerCallbackQuery)

    stored = await services.shopping.get_item(item.id, household.id)
    assert stored is not None
    assert stored.status == "bought"
    assert stored.bought_at == first_bought_at


async def test_move_checked_to_pantry_and_clear_with_confirmation(
    dispatcher, bot, session, services, household
) -> None:
    milk = await services.shopping.add_item(
        household.id, "Milk", 2, "l", "dairy", USER_ID, NOW
    )
    bread = await services.shopping.add_item(
        household.id, "Bread", 1, "pcs", "bakery", USER_ID, NOW
    )
    await services.shopping.toggle_item(milk.id, household.id, NOW, expected_status="open")
    await open_checklist(dispatcher, bot)

    await dispatcher.feed_update(
        bot,
        callback_update(checklist_callback(ShopCB(action="all").pack(), callback_id="cb-all")),
    )
    moved = await services.shopping.get_item(milk.id, household.id)
    assert moved is not None
    assert moved.status == "removed"
    assert moved.pantry_item_id is not None
    summary = session.sent_texts()[-1]
    assert "Moved to the pantry" in summary
    assert "Milk" in summary
    assert session.callbacks_answered()[-1].text == "Moved 1 item(s)"
    assert len(session.of_type(EditMessageText)) == 1

    await services.shopping.toggle_item(bread.id, household.id, NOW, expected_status="open")
    await open_checklist(dispatcher, bot)
    await dispatcher.feed_update(
        bot,
        callback_update(
            checklist_callback(
                ShopCB(action="clear_bought").pack(), callback_id="cb-clear"
            )
        ),
    )
    assert "Discard 1 checked item(s)?" in session.sent_texts()[-1]
    assert session.callbacks_answered()[-1].text == "Confirm below"

    await dispatcher.feed_update(
        bot,
        callback_update(
            make_callback(
                ClearConfirmCB(action="no").pack(),
                message=make_message("confirm", message_id=900),
                callback_id="cb-no",
            )
        ),
    )
    still_bought = await services.shopping.get_item(bread.id, household.id)
    assert still_bought is not None
    assert still_bought.status == "bought"
    assert session.callbacks_answered()[-1].text == "Cancelled"

    await dispatcher.feed_update(
        bot,
        callback_update(
            checklist_callback(
                ShopCB(action="clear_bought").pack(), callback_id="cb-clear-2"
            )
        ),
    )
    await dispatcher.feed_update(
        bot,
        callback_update(
            make_callback(
                ClearConfirmCB(action="yes").pack(),
                message=make_message("confirm", message_id=901),
                callback_id="cb-yes",
            )
        ),
    )
    discarded = await services.shopping.get_item(bread.id, household.id)
    assert discarded is not None
    assert discarded.status == "removed"
    counts = await services.shopping.counts(household.id)
    assert counts.open_items == 0
    assert counts.bought_items == 0


async def test_stranger_is_denied_on_message_and_callback(
    dispatcher, bot, session, services
) -> None:
    stranger_message = make_message("/list", user=OTHER_USER)
    await dispatcher.feed_update(bot, message_update(stranger_message))
    texts = session.sent_texts()
    assert len(texts) == 1
    assert "private" in texts[0].lower()

    await dispatcher.feed_update(
        bot,
        callback_update(
            make_callback(
                ShopCB(action="all").pack(),
                user=OTHER_USER,
                callback_id="stranger-call",
            )
        ),
    )
    answers = session.callbacks_answered()
    assert len(answers) == 1
    assert answers[0].show_alert is True
    assert len(session.of_type(EditMessageText)) == 0

    sent_before = len(session.sent_texts())
    group = Chat(id=-100999, type="group", title="Home")
    await dispatcher.feed_update(
        bot,
        message_update(make_message("/list", user=OTHER_USER, chat=group)),
    )
    assert len(session.sent_texts()) == sent_before
