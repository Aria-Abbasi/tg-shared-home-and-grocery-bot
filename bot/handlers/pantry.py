"""Pantry inventory, expiry alerts, and the consume-quantity flow."""

from __future__ import annotations

import logging
import math

from aiogram import F, Router
from aiogram.exceptions import TelegramBadRequest
from aiogram.filters import Command, StateFilter
from aiogram.fsm.context import FSMContext
from aiogram.types import CallbackQuery, InlineKeyboardMarkup, Message

from bot.callbacks import ExpiryCB, NavCB, PantryCB
from bot.keyboards import empty_keyboard, expiry_keyboard
from bot.render import esc, expiry_card_text, quantity_text
from bot.screens import edit_pantry_view, send_expiring, send_pantry
from bot.services import Services
from bot.states import Consume
from db.models import format_quantity
from db.pantry_store import PantryItemNotFound, StoreError

logger = logging.getLogger(__name__)
def build_router() -> Router:
    router = Router(name="pantry")



    @router.message(Command("pantry"))
    async def cmd_pantry(message: Message, services: Services) -> None:
        await send_pantry(message, services)


    @router.message(Command("expiring"))
    async def cmd_expiring(message: Message, services: Services) -> None:
        await send_expiring(message, services)


    @router.callback_query(NavCB.filter((F.action == "page") & (F.screen == "pantry")))
    async def paginate_pantry(
        callback: CallbackQuery,
        callback_data: NavCB,
        services: Services,
    ) -> None:
        if callback.message is None:
            await callback.answer("This pantry message is unavailable.", show_alert=True)
            return
        await callback.answer(f"Page {callback_data.page + 1}")
        await edit_pantry_view(callback.message, services, callback_data.page)


    @router.callback_query(PantryCB.filter(F.action == "consume"))
    async def start_consume(
        callback: CallbackQuery,
        callback_data: PantryCB,
        state: FSMContext,
        services: Services,
    ) -> None:
        household = await services.default_household()
        item = await services.pantry.get_item(callback_data.item_id, household.id)
        if item is None or item.is_consumed:
            await callback.answer("That item is no longer in the pantry.", show_alert=True)
            if callback.message is not None:
                await edit_pantry_view(callback.message, services)
            return
        await state.set_state(Consume.quantity)
        await state.update_data(
            item_id=item.id,
            household_id=household.id,
            name=item.name,
            available=item.quantity,
            unit=item.unit,
        )
        await callback.answer("Selected")
        if callback.message is not None:
            await callback.message.answer(
                f"How much <b>{esc(item.name)}</b> did you use? "
                f"Available: {esc(quantity_text(item.quantity, item.unit).strip())}. "
                "Send a number or 'all'."
            )


    @router.message(StateFilter(Consume.quantity))
    async def finish_consume(
        message: Message,
        state: FSMContext,
        services: Services,
    ) -> None:
        data = await state.get_data()
        item_id = data.get("item_id")
        household_id = data.get("household_id")
        available = float(data.get("available") or 0)
        if not item_id or not household_id or available <= 0:
            await state.clear()
            await message.answer("That selection expired. Open /pantry and pick the item again.")
            return
        text = (message.text or "").strip().lower()
        if text in {"all", "everything", "whole"}:
            amount = available
        else:
            try:
                amount = float(text.replace(",", "."))
            except (ValueError, OverflowError):
                await message.answer("Send a real number such as 2, or 'all'. Or /cancel.")
                return
            if not math.isfinite(amount) or amount <= 0:
                await message.answer(
                    "Send a real number greater than zero, or 'all'. Or /cancel."
                )
                return
            amount = min(amount, available)
        try:
            item = await services.pantry.consume(item_id, household_id, amount, services.now())
        except PantryItemNotFound:
            await state.clear()
            await message.answer("That item is gone from the pantry. Open /pantry to refresh.")
            return
        await state.clear()
        if item.is_consumed:
            await message.answer(
                f"<b>{esc(item.name)}</b> is finished and no longer in the pantry."
            )
        else:
            await message.answer(
                f"Recorded {esc(format_quantity(amount))} {esc(item.unit)} of "
                f"<b>{esc(item.name)}</b>. {esc(format_quantity(item.quantity))} left."
            )


    @router.callback_query(PantryCB.filter(F.action == "extend"))
    async def extend_from_list(
        callback: CallbackQuery,
        callback_data: PantryCB,
        services: Services,
    ) -> None:
        household = await services.default_household()
        try:
            updated = await services.pantry.extend_expiry(
                callback_data.item_id,
                household.id,
                3,
                services.today,
            )
        except PantryItemNotFound:
            await callback.answer("That item is no longer in the pantry.", show_alert=True)
            if callback.message is not None:
                await edit_pantry_view(callback.message, services)
            return
        except StoreError as exc:
            await callback.answer(f"Could not extend: {exc}", show_alert=True)
            return
        await callback.answer("Extended 3 days")
        if callback.message is not None:
            await edit_pantry_view(callback.message, services)
        await services.action_log.log(
            household.id,
            callback.from_user.id,
            "extend_expiry",
            {
                "item_id": updated.id,
                "expires_on": updated.expires_on.isoformat() if updated.expires_on else None,
            },
            services.now(),
        )


    @router.callback_query(ExpiryCB.filter())
    async def expiry_action(
        callback: CallbackQuery,
        callback_data: ExpiryCB,
        services: Services,
    ) -> None:
        household = await services.default_household()
        item = await services.pantry.get_item(callback_data.item_id, household.id)
        if item is None:
            await callback.answer("This item is gone.", show_alert=True)
            if callback.message is not None:
                await _edit_card(
                    callback.message,
                    "This alert is no longer active.",
                    empty_keyboard(),
                )
            return
        today = services.today
        if callback_data.action == "consume":
            updated = await services.pantry.consume(
                item.id, household.id, item.quantity, services.now()
            )
            await callback.answer("Marked consumed")
            if callback.message is not None:
                await _edit_card(
                    callback.message,
                    expiry_card_text(updated, today, resolved="✅ Marked as consumed."),
                    empty_keyboard(),
                )
            return
        if callback_data.action == "extend":
            try:
                updated = await services.pantry.extend_expiry(item.id, household.id, 3, today)
            except StoreError as exc:
                await callback.answer(f"Could not extend: {exc}", show_alert=True)
                return
            await callback.answer("Extended 3 days")
            if callback.message is not None:
                await _edit_card(
                    callback.message,
                    expiry_card_text(updated, today),
                    expiry_keyboard(updated.id),
                )
            return
        if callback_data.action == "restock":
            claim_key = f"expiry-restock:{item.id}:{services.local_day()}"
            claimed = await services.action_log.claim(
                claim_key,
                household.id,
                "expiry_restock",
                services.now(),
            )
            if not claimed:
                await callback.answer("Already added to the shopping list today.")
                if callback.message is not None:
                    await _edit_card(
                        callback.message,
                        expiry_card_text(
                            item,
                            today,
                            resolved="🛒 Already added to the shopping list.",
                        ),
                        empty_keyboard(),
                    )
                return
            try:
                await services.shopping.add_item(
                    household.id,
                    item.name,
                    item.quantity,
                    item.unit,
                    item.category,
                    callback.from_user.id,
                    services.now(),
                )
            except StoreError as exc:
                await services.action_log.release(claim_key)
                await callback.answer(f"Could not add to the list: {exc}", show_alert=True)
                return
            await callback.answer("Added to the shopping list")
            if callback.message is not None:
                await _edit_card(
                    callback.message,
                    expiry_card_text(item, today, resolved="🛒 Added to the shopping list."),
                    empty_keyboard(),
                )
            return
        await callback.answer("Unknown expiry action", show_alert=True)


    async def _edit_card(
        message: Message,
        text: str,
        markup: InlineKeyboardMarkup | None,
    ) -> None:
        try:
            await message.edit_text(text, reply_markup=markup)
        except TelegramBadRequest as exc:
            lowered = str(exc).lower()
            if "message is not modified" in lowered:
                return
            logger.info("expiry_card_edit_skipped")

    return router
