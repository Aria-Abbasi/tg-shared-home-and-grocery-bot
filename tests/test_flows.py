"""End-to-end flows through the dispatcher: FSM, previews, scanning, commands."""

from __future__ import annotations

from datetime import date, timedelta

from aiogram.methods import AnswerCallbackQuery, SendMessage
from aiogram.types import PhotoSize

from bot.callbacks import (
    AddCB,
    ClearConfirmCB,
    ConfirmCB,
    FlowCB,
    MenuCB,
    NavCB,
    PantryCB,
    ShopCB,
)
from bot.factory import ERROR_TEXT
from tests.conftest import (
    NOW,
    USER_ID,
    callback_update,
    make_callback,
    make_message,
    message_update,
)
from tests.test_barcode import EAN13

TODAY = date(2025, 3, 10)


class FakeDecoder:
    def __init__(self, value: str) -> None:
        self.value = value

    def decode(self, image: bytes) -> str | None:
        return self.value


async def feed(dispatcher, bot, text: str) -> None:
    await dispatcher.feed_update(bot, message_update(make_message(text)))


async def press(
    dispatcher, bot, data: str, *, message_id: int = 700, callback_id: str = "cb"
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


async def test_manual_add_fsm_persists_item(dispatcher, bot, session, services, household) -> None:
    await feed(dispatcher, bot, "/add")
    assert "Manual add" in session.sent_texts()[-1]

    await feed(dispatcher, bot, "Milk")
    assert "How much" in session.sent_texts()[-1]

    await feed(dispatcher, bot, "2 l")
    assert "Choose an aisle" in session.sent_texts()[-1]

    await press(
        dispatcher,
        bot,
        FlowCB(step="category", value="dairy").pack(),
        message_id=702,
        callback_id="cat",
    )
    assert "Where do you keep" in session.edited_texts()[-1]

    await press(
        dispatcher,
        bot,
        FlowCB(step="location", value="fridge").pack(),
        message_id=703,
        callback_id="loc",
    )
    assert "expire" in session.edited_texts()[-1]

    await feed(dispatcher, bot, "in 3 days")
    assert "Add <b>Milk</b> to the pantry?" in session.sent_texts()[-1]

    await press(
        dispatcher,
        bot,
        ConfirmCB(action="yes").pack(),
        message_id=704,
        callback_id="save",
    )
    items = await services.pantry.list_active(household.id)
    assert len(items) == 1
    item = items[0]
    assert item.name == "Milk"
    assert item.quantity == 2
    assert item.unit == "l"
    assert item.category == "dairy"
    assert item.location == "fridge"
    assert item.expires_on == TODAY + timedelta(days=3)
    assert "Added <b>Milk</b>" in session.edited_texts()[-1]
    assert session.callbacks_answered()[-1].text == "Added to the pantry"

    await feed(dispatcher, bot, "stray text")
    assert "did not understand" in session.sent_texts()[-1]


async def test_bad_quantity_reprompts_and_confirm_no_cancels(
    dispatcher, bot, session, services, household
) -> None:
    await feed(dispatcher, bot, "/add")
    await feed(dispatcher, bot, "Tea")
    await feed(dispatcher, bot, "lots")
    assert "Send a quantity" in session.sent_texts()[-1]

    await feed(dispatcher, bot, "1 pack")
    await press(dispatcher, bot, FlowCB(step="category", value="pantry").pack(), callback_id="cat")
    await press(dispatcher, bot, FlowCB(step="location", value="pantry").pack(), callback_id="loc")
    await feed(dispatcher, bot, "skip")
    assert "No expiry date" in session.sent_texts()[-1]

    await press(dispatcher, bot, ConfirmCB(action="no").pack(), callback_id="no")
    assert session.edited_texts()[-1] == "Discarded. Nothing was added."
    assert await services.pantry.list_active(household.id) == []

    await feed(dispatcher, bot, "/add")
    await feed(dispatcher, bot, "Coffee")
    await feed(dispatcher, bot, "/cancel")
    assert "Cancelled" in session.sent_texts()[-1]
    await feed(dispatcher, bot, "Coffee")
    assert "did not understand" in session.sent_texts()[-1]
    assert await services.pantry.list_active(household.id) == []

    bread = await services.shopping.add_item(
        household.id, "Bread", 1, "pcs", "bakery", USER_ID, NOW
    )
    await services.shopping.toggle_item(bread.id, household.id, NOW, expected_status="open")
    await feed(dispatcher, bot, "/add")
    assert "Manual add" in session.sent_texts()[-1]
    await press(
        dispatcher,
        bot,
        ShopCB(action="clear_bought").pack(),
        callback_id="clear-in-fsm",
    )
    assert "Discard 1 checked item(s)?" in session.sent_texts()[-1]
    await press(
        dispatcher,
        bot,
        ClearConfirmCB(action="yes").pack(),
        callback_id="clear-in-fsm-yes",
    )
    cleared = await services.shopping.get_item(bread.id, household.id)
    assert cleared is not None
    assert cleared.status == "removed"
    await feed(dispatcher, bot, "/cancel")


async def test_add_preview_apply_discard_and_expiry(
    dispatcher, bot, session, services, household
) -> None:
    await feed(dispatcher, bot, "/add")
    assert "Manual add" in session.sent_texts()[-1]

    await feed(dispatcher, bot, "/add milk and eggs ran out")
    preview = session.sent_texts()[-1]
    assert "Review before applying" in preview
    assert "matched local rules" in preview
    apply_data = _button_data(session, "add:apply:")

    await feed(dispatcher, bot, "hello")
    assert "did not understand" in session.sent_texts()[-1]

    await press(dispatcher, bot, apply_data, callback_id="apply-1")
    shopping = await services.shopping.list_active(household.id)
    assert {item.name for item in shopping} == {"milk", "eggs"}
    assert "Applied" in session.edited_texts()[-1]
    assert session.callbacks_answered()[-1].text == "Applied"

    await feed(dispatcher, bot, "put 2 chicken in the freezer expiring Friday")
    assert "did not understand" in session.sent_texts()[-1]

    await feed(dispatcher, bot, "/add put 2 chicken in the freezer expiring Friday")
    await press(dispatcher, bot, _button_data(session, "add:apply:"), callback_id="apply-2")
    active = await services.pantry.list_active(household.id)
    chicken = [item for item in active if item.name == "chicken"]
    assert len(chicken) == 1
    assert chicken[0].location == "freezer"
    assert chicken[0].expires_on == TODAY + timedelta(days=4)

    eggs = await services.pantry.add_item(
        household.id, "Eggs", 6, "pcs", "dairy", "fridge", None, None, NOW
    )
    await feed(dispatcher, bot, "/add used 2 eggs")
    await press(dispatcher, bot, _button_data(session, "add:apply:"), callback_id="apply-3")
    refreshed = await services.pantry.get_item(eggs.id, household.id)
    assert refreshed is not None
    assert refreshed.quantity == 4

    await feed(dispatcher, bot, "/add what is in the freezer?")
    assert "Inventory check" in session.sent_texts()[-1]
    await press(dispatcher, bot, _button_data(session, "add:apply:"), callback_id="apply-4")
    inventory_result = session.edited_texts()[-1]
    assert "Freezer: 1 item(s)" in inventory_result
    assert "chicken" in inventory_result
    assert "Eggs" not in inventory_result

    await feed(dispatcher, bot, "/add milk and eggs ran out")
    discard_data = _button_data(session, "add:discard:")
    await press(dispatcher, bot, discard_data, callback_id="discard")
    assert session.edited_texts()[-1] == "Discarded. Nothing changed."
    token = AddCB.unpack(discard_data).token
    await press(
        dispatcher,
        bot,
        AddCB(action="apply", token=token).pack(),
        callback_id="expired",
    )
    answers = session.callbacks_answered()
    assert answers[-1].show_alert is True
    assert "expired" in (answers[-1].text or "").lower()
    assert session.edited_texts()[-1] == "This preview expired. Send /add again."


async def test_scan_photo_miss_then_name_and_cache_hit(
    settings, database, clock, make_services, dispatcher_factory, bot, session, household
) -> None:
    async def photo_loader(_bot, _message) -> bytes:
        return b"barcode-image"

    custom = make_services(
        decoder=FakeDecoder(EAN13),
        photo_loader=photo_loader,
    )
    dispatcher = dispatcher_factory(custom)
    photo = PhotoSize(file_id="photo-1", file_unique_id="photo-u", width=200, height=200)

    await feed(dispatcher, bot, "/scan")
    assert "barcode" in session.sent_texts()[-1].lower()

    await dispatcher.feed_update(
        bot,
        message_update(make_message(photo=[photo])),
    )
    prompt = session.sent_texts()[-1]
    assert "Send the product name" in prompt

    await feed(dispatcher, bot, "Barilla Pasta")
    items = await custom.pantry.list_active(household.id)
    assert len(items) == 1
    assert items[0].name == "Barilla Pasta"
    assert items[0].barcode == EAN13
    assert items[0].category == "pantry"
    cached = await custom.barcodes.get(EAN13)
    assert cached is not None
    assert cached.name == "Barilla Pasta"

    await feed(dispatcher, bot, "/scan")
    await dispatcher.feed_update(
        bot,
        message_update(make_message(photo=[photo])),
    )
    assert "Added <b>Barilla Pasta</b>" in session.sent_texts()[-1]
    assert len(await custom.pantry.list_active(household.id)) == 2


async def test_commands_menu_and_pagination(
    dispatcher, bot, session, services, household
) -> None:
    for index in range(7):
        await services.shopping.add_item(
            household.id, f"Shop {index}", 1, "pcs", "other", USER_ID, NOW
        )
        await services.pantry.add_item(
            household.id,
            f"Stock {index}",
            1,
            "pcs",
            "pantry",
            "pantry",
            None,
            None,
            NOW,
        )

    await feed(dispatcher, bot, "/start")
    assert "Test Home" in session.sent_texts()[-1]
    assert session.of_type(SendMessage)[-1].reply_markup is not None

    await feed(dispatcher, bot, "/help")
    assert "/scan" in session.sent_texts()[-1]

    await feed(dispatcher, bot, "/household")
    assert "Members: 1" in session.sent_texts()[-1]
    assert str(USER_ID) in session.sent_texts()[-1]

    await feed(dispatcher, bot, "/stats")
    stats = session.sent_texts()[-1]
    assert "Shopping list: 7 open" in stats
    assert "Pantry: 7 active" in stats

    await feed(dispatcher, bot, "/list")
    assert "Page 1 of 2" in session.sent_texts()[-1]
    await press(
        dispatcher,
        bot,
        NavCB(action="page", page=1, screen="shop").pack(),
        callback_id="nav-1",
    )
    assert "Page 2 of 2" in session.edited_texts()[-1]
    assert session.callbacks_answered()[-1].text == "Page 2"

    await press(
        dispatcher,
        bot,
        NavCB(action="page", page=99, screen="shop").pack(),
        callback_id="nav-99",
    )
    assert "Page 2 of 2" in session.edited_texts()[-1]

    await feed(dispatcher, bot, "/shop")
    assert "Shared shopping list" in session.edited_texts()[-1]

    await feed(dispatcher, bot, "/pantry")
    assert "Page 1 of 2" in session.sent_texts()[-1]
    await press(
        dispatcher,
        bot,
        NavCB(action="page", page=1, screen="pantry").pack(),
        callback_id="pantry-nav",
    )
    assert "Page 2 of 2" in session.edited_texts()[-1]

    await press(dispatcher, bot, MenuCB(action="list").pack(), callback_id="menu-list")
    assert session.callbacks_answered()[-1].text == "Opening the list"
    await press(dispatcher, bot, MenuCB(action="pantry").pack(), callback_id="menu-pantry")
    assert session.callbacks_answered()[-1].text == "Opening the pantry"
    await press(dispatcher, bot, MenuCB(action="expiring").pack(), callback_id="menu-exp")
    assert "Nothing expires" in session.sent_texts()[-1]
    await press(dispatcher, bot, MenuCB(action="stats").pack(), callback_id="menu-stats")
    assert session.callbacks_answered()[-1].text == "Counting"
    await press(dispatcher, bot, MenuCB(action="bogus").pack(), callback_id="menu-bogus")
    assert session.callbacks_answered()[-1].show_alert is True


async def test_pantry_flow_expiring_and_unknown_inputs(
    dispatcher, bot, session, services, household
) -> None:
    milk = await services.pantry.add_item(
        household.id, "Milk", 2, "l", "dairy", "fridge", TODAY + timedelta(days=1), None, NOW
    )
    bread = await services.pantry.add_item(
        household.id, "Bread", 1, "pcs", "bakery", "pantry", TODAY, None, NOW
    )

    await feed(dispatcher, bot, "/expiring")
    expiring_texts = session.sent_texts()[-2:]
    assert any("Bread" in text for text in expiring_texts)
    assert any("Milk" in text for text in expiring_texts)

    await feed(dispatcher, bot, "/pantry")
    pantry_text = session.sent_texts()[-1]
    assert "Milk" in pantry_text
    assert "Bread" in pantry_text

    await press(
        dispatcher,
        bot,
        PantryCB(action="consume", item_id=milk.id).pack(),
        callback_id="use-milk",
    )
    assert session.callbacks_answered()[-1].text == "Selected"
    assert "How much <b>Milk</b>" in session.sent_texts()[-1]

    await feed(dispatcher, bot, "0.5")
    recorded = await services.pantry.get_item(milk.id, household.id)
    assert recorded is not None
    assert recorded.quantity == 1.5
    assert "Recorded 0.5 l" in session.sent_texts()[-1]

    await press(
        dispatcher,
        bot,
        PantryCB(action="consume", item_id=milk.id).pack(),
        callback_id="use-milk-nan",
    )
    await feed(dispatcher, bot, "nan")
    assert "real number" in session.sent_texts()[-1]
    unchanged = await services.pantry.get_item(milk.id, household.id)
    assert unchanged is not None
    assert unchanged.quantity == 1.5
    await feed(dispatcher, bot, "/cancel")

    await feed(dispatcher, bot, "/pantry")
    await press(
        dispatcher,
        bot,
        PantryCB(action="extend", item_id=bread.id).pack(),
        callback_id="extend-bread",
    )
    extended = await services.pantry.get_item(bread.id, household.id)
    assert extended is not None
    assert extended.expires_on == TODAY + timedelta(days=3)
    assert session.callbacks_answered()[-1].text == "Extended 3 days"

    await press(dispatcher, bot, "mystery:payload", callback_id="unknown-cb")
    assert session.callbacks_answered()[-1].text == "That control has expired. Reopen the screen."

    await feed(dispatcher, bot, "hello there")
    assert "did not understand" in session.sent_texts()[-1]


async def test_error_handler_replies_gracefully(
    dispatcher, bot, session, services, household, monkeypatch
) -> None:
    async def broken(*args, **kwargs):
        raise RuntimeError("storage failed")

    monkeypatch.setattr(services.shopping, "list_active", broken)
    await feed(dispatcher, bot, "/list")
    assert "Something went wrong" in session.sent_texts()[-1]
    assert ERROR_TEXT in session.sent_texts()[-1]

    monkeypatch.setattr(services.shopping, "get_item", broken)
    item_id = "00000000000000000000000000000000"
    data = ShopCB(action="toggle", item_id=item_id, state="open").pack()
    await press(dispatcher, bot, data, callback_id="broken-cb")
    answers = session.callbacks_answered()
    assert isinstance(answers[-1], AnswerCallbackQuery)
    assert ERROR_TEXT in (answers[-1].text or "")


def _button_data(session, prefix: str) -> str:
    for sent in reversed(session.of_type(SendMessage)):
        if sent.reply_markup is None:
            continue
        for row in sent.reply_markup.inline_keyboard:
            for button in row:
                data = button.callback_data or ""
                if data.startswith(prefix):
                    return data
    raise AssertionError(f"no button with prefix {prefix}")
