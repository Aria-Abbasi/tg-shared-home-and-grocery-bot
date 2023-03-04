"""Natural-language previews and the manual add-item FSM."""

from __future__ import annotations

import logging
import re
from datetime import date

from aiogram import F, Router
from aiogram.filters import Command, StateFilter
from aiogram.fsm.context import FSMContext
from aiogram.types import CallbackQuery, Message

from bot.callbacks import AddCB, ConfirmCB, FlowCB
from bot.keyboards import (
    category_keyboard,
    confirm_keyboard,
    location_keyboard,
    menu_keyboard,
    pending_keyboard,
)
from bot.render import action_result_text, esc, pending_text
from bot.services import Services
from bot.states import AddItem
from db.models import format_quantity
from db.pantry_store import StoreError
from nlp.pantry_parser import resolve_date_phrase
from nlp.taxonomy import (
    CATEGORIES,
    LOCATIONS,
    category_label,
    normalize_category,
    normalize_unit,
)
from time_utils import human_day

logger = logging.getLogger(__name__)
def build_router() -> Router:
    router = Router(name="add")


    _QUANTITY_PATTERN = re.compile(r"^(?P<quantity>\d+(?:[.,]\d+)?)\s*(?P<unit>[A-Za-z]+)?$")
    SKIP_WORDS = {"skip", "none", "no", "no expiry", "never"}


    @router.message(Command("add"))
    async def cmd_add(message: Message, state: FSMContext, services: Services) -> None:
        text = ""
        if message.text:
            parts = message.text.split(maxsplit=1)
            if len(parts) > 1:
                text = parts[1].strip()
        if text:
            await state.clear()
            if message.from_user is not None:
                services.confirmations.clear(message.from_user.id)
            await preview_actions(message, services, text)
            return
        await state.clear()
        if message.from_user is not None:
            services.confirmations.clear(message.from_user.id)
        await state.set_state(AddItem.name)
        await message.answer(
            "Manual add. Send the product name, or /cancel.\n"
            "You can also type /add 2 l milk to use the parser."
        )


    async def preview_actions(message: Message, services: Services, text: str) -> None:
        if message.from_user is None:
            return
        household = await services.household_for(message.from_user.id)
        parsed = await services.parser.parse(text, services.today, household.id)
        if parsed.is_empty:
            await message.answer(
                "I could not turn that into an action. Try /add milk and eggs ran out, "
                "or /add 500 g rice.",
                reply_markup=menu_keyboard(),
            )
            return
        proposal = services.proposals.put(
            household.id,
            message.from_user.id,
            parsed.actions,
            parsed.source,
        )
        await message.answer(
            pending_text(parsed.actions, parsed.source, household.title),
            reply_markup=pending_keyboard(proposal.token),
        )


    @router.callback_query(AddCB.filter())
    async def resolve_preview(
        callback: CallbackQuery,
        callback_data: AddCB,
        services: Services,
    ) -> None:
        if callback_data.action not in {"apply", "discard"}:
            await callback.answer("Unknown preview action", show_alert=True)
            return
        proposal = services.proposals.claim(callback_data.token)
        if proposal is None or proposal.user_id != callback.from_user.id:
            await callback.answer("This preview expired. Send /add again.", show_alert=True)
            if callback.message is not None:
                await _safe_edit(callback.message, "This preview expired. Send /add again.")
            return
        if callback_data.action == "discard":
            await callback.answer("Discarded")
            if callback.message is not None:
                await _safe_edit(callback.message, "Discarded. Nothing changed.")
            return
        household = await services.households.get(proposal.household_id)
        household_title = (
            household.title
            if household is not None
            else services.settings.default_household_title
        )
        try:
            result = await services.apply_actions(
                proposal.household_id,
                callback.from_user.id,
                list(proposal.actions),
            )
        except (StoreError, ValueError) as exc:
            logger.warning("preview_apply_failed", exc_info=True)
            await callback.answer(f"Could not apply: {exc}", show_alert=True)
            if callback.message is not None:
                await _safe_edit(callback.message, "Could not apply this preview. Send /add again.")
            return
        await callback.answer("Applied")
        await services.action_log.log(
            proposal.household_id,
            callback.from_user.id,
            "apply_actions",
            {
                "types": [action.type for action in proposal.actions],
                "shopping": len(result.shopping_added),
                "pantry": len(result.pantry_added),
                "consumed": len(result.consumed),
            },
            services.now(),
        )
        if callback.message is not None:
            await _safe_edit(callback.message, action_result_text(result, household_title))


    @router.message(StateFilter(AddItem.name))
    async def add_name(message: Message, state: FSMContext) -> None:
        text = (message.text or "").strip()
        if not text or text.startswith("/") or len(text) > 80:
            await message.answer("Send a product name up to 80 characters, or /cancel.")
            return
        await state.update_data(name=" ".join(text.split()))
        await state.set_state(AddItem.quantity)
        await message.answer(
            f"How much <b>{esc(text)}</b>? Send a number with an optional unit: "
            "2 l, 500 g, 1 pack, or just 3."
        )


    @router.message(StateFilter(AddItem.quantity))
    async def add_quantity(message: Message, state: FSMContext) -> None:
        text = (message.text or "").strip()
        match = _QUANTITY_PATTERN.fullmatch(text)
        if match is None:
            await message.answer("Send a quantity such as 2, 1.5 kg, 500 g, or 1 pack. Or /cancel.")
            return
        try:
            quantity = float(match.group("quantity").replace(",", "."))
        except ValueError:
            await message.answer("Send a quantity such as 2, 1.5 kg, 500 g, or 1 pack.")
            return
        if quantity <= 0 or quantity > 100_000:
            await message.answer("Quantity must be greater than zero. Try again or /cancel.")
            return
        unit = normalize_unit(match.group("unit"))
        data = await state.get_data()
        name = data.get("name") or "this item"
        await state.update_data(quantity=quantity, unit=unit)
        await state.set_state(AddItem.category)
        await message.answer(
            f"Choose an aisle for <b>{esc(name)}</b>.",
            reply_markup=category_keyboard(),
        )


    @router.callback_query(FlowCB.filter(F.step == "category"), StateFilter(AddItem.category))
    async def choose_category(
        callback: CallbackQuery,
        callback_data: FlowCB,
        state: FSMContext,
    ) -> None:
        if callback_data.value not in CATEGORIES:
            await callback.answer("Unknown aisle", show_alert=True)
            return
        data = await state.get_data()
        name = data.get("name") or "this item"
        await state.update_data(category=callback_data.value)
        await state.set_state(AddItem.location)
        await callback.answer(category_label(callback_data.value))
        if callback.message is not None:
            await callback.message.edit_text(
                f"Where do you keep <b>{esc(name)}</b>?",
                reply_markup=location_keyboard(),
            )


    @router.callback_query(FlowCB.filter(F.step == "location"), StateFilter(AddItem.location))
    async def choose_location(
        callback: CallbackQuery,
        callback_data: FlowCB,
        state: FSMContext,
    ) -> None:
        if callback_data.value not in LOCATIONS:
            await callback.answer("Unknown location", show_alert=True)
            return
        data = await state.get_data()
        name = data.get("name") or "this item"
        await state.update_data(location=callback_data.value)
        await state.set_state(AddItem.expiry)
        await callback.answer(callback_data.value.capitalize())
        if callback.message is not None:
            await callback.message.edit_text(
                f"When does <b>{esc(name)}</b> expire? Send YYYY-MM-DD, 'in 3 days', "
                "or 'skip'."
            )


    @router.message(StateFilter(AddItem.expiry))
    async def add_expiry(message: Message, state: FSMContext, services: Services) -> None:
        text = (message.text or "").strip()
        if not text or text.startswith("/"):
            await message.answer("Send a date like 2025-03-14, 'in 3 days', or 'skip'.")
            return
        lowered = text.lower()
        if lowered in SKIP_WORDS:
            expires_on: date | None = None
        else:
            expires_on = resolve_date_phrase(text, services.today)
            if expires_on is None:
                await message.answer(
                    "I could not read that date. Send YYYY-MM-DD, 'in 3 days', or 'skip'."
                )
                return
        data = await state.get_data()
        required = ("name", "quantity", "unit", "category", "location")
        if any(data.get(key) is None for key in required):
            await state.clear()
            await message.answer("That entry expired. Start again with /add.")
            return
        await state.update_data(expires_on=expires_on.isoformat() if expires_on else "")
        await state.set_state(AddItem.confirm)
        if message.from_user is not None:
            household = await services.default_household()
            services.confirmations.put(household.id, message.from_user.id, "add:manual")
        quantity = float(data["quantity"])
        summary = [
            f"Add <b>{esc(data['name'])}</b> to the pantry?",
            (
                f"{esc(format_quantity(quantity))} {esc(data['unit'])} · "
                f"{esc(category_label(str(data['category'])))} · "
                f"{esc(str(data['location']).capitalize())}"
            ),
            (
                f"Expires {esc(human_day(expires_on, services.today))} "
                f"({expires_on.isoformat()})"
                if expires_on
                else "No expiry date"
            ),
        ]
        await message.answer("\n".join(summary), reply_markup=confirm_keyboard())


    @router.callback_query(ConfirmCB.filter(), StateFilter(AddItem.confirm))
    async def confirm_manual_add(
        callback: CallbackQuery,
        callback_data: ConfirmCB,
        state: FSMContext,
        services: Services,
    ) -> None:
        confirmation = services.confirmations.take(callback.from_user.id, "add:manual")
        if confirmation is None:
            await state.clear()
            await callback.answer(
                "This confirmation expired or was already used.",
                show_alert=True,
            )
            if callback.message is not None:
                await _safe_edit(
                    callback.message,
                    "This confirmation expired. Start again with /add.",
                )
            return
        if callback_data.action != "yes":
            await state.clear()
            await callback.answer("Discarded")
            if callback.message is not None:
                await _safe_edit(callback.message, "Discarded. Nothing was added.")
            return
        data = await state.get_data()
        required = ("name", "quantity", "unit", "category", "location")
        if any(data.get(key) in (None, "") for key in required):
            await state.clear()
            await callback.answer("That entry expired. Start again with /add.", show_alert=True)
            return
        expires_raw = data.get("expires_on") or ""
        try:
            expires_on = date.fromisoformat(expires_raw) if expires_raw else None
        except ValueError:
            expires_on = None
        household = await services.default_household()
        await state.clear()
        try:
            item = await services.pantry.add_item(
                household.id,
                str(data["name"]),
                float(data["quantity"]),
                str(data["unit"]),
                normalize_category(str(data["category"]), str(data["name"])),
                str(data["location"]),
                expires_on,
                None,
                services.now(),
            )
        except (StoreError, ValueError) as exc:
            await callback.answer(f"Could not save: {exc}", show_alert=True)
            return
        await callback.answer("Added to the pantry")
        await services.action_log.log(
            household.id,
            callback.from_user.id,
            "manual_add",
            {"item_id": item.id, "name": item.name},
            services.now(),
        )
        if callback.message is not None:
            await _safe_edit(
                callback.message,
                f"✅ Added <b>{esc(item.name)}</b> to the {esc(item.location)} "
                f"({esc(format_quantity(item.quantity))} {esc(item.unit)}).",
            )


    async def _safe_edit(message: Message, text: str) -> None:
        from aiogram.exceptions import TelegramBadRequest

        try:
            await message.edit_text(text)
        except TelegramBadRequest as exc:
            if "message is not modified" in str(exc).lower():
                return
            logger.info("add_message_edit_skipped")

    return router
