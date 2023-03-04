"""The single live shopping checklist and its bought-to-pantry transfer."""

from __future__ import annotations

import logging

from aiogram import F, Router
from aiogram.exceptions import TelegramBadRequest
from aiogram.filters import Command
from aiogram.types import CallbackQuery, Message

from bot.callbacks import ClearConfirmCB, NavCB, ShopCB
from bot.keyboards import clear_confirm_keyboard
from bot.render import moved_summary_text
from bot.screens import (
    refresh_stored_checklist,
    send_checklist,
    update_checklist,
)
from bot.services import Services

logger = logging.getLogger(__name__)
def build_router() -> Router:
    router = Router(name="shopping")



    @router.message(Command("list"))
    async def cmd_list(message: Message, services: Services) -> None:
        await send_checklist(message, services)


    @router.message(Command("shop"))
    async def cmd_shop(message: Message, services: Services) -> None:
        await send_checklist(message, services)


    @router.callback_query(NavCB.filter((F.action == "page") & (F.screen == "shop")))
    async def paginate(
        callback: CallbackQuery,
        callback_data: NavCB,
        services: Services,
    ) -> None:
        if callback.message is None:
            await callback.answer("This checklist message is unavailable.", show_alert=True)
            return
        await callback.answer(f"Page {callback_data.page + 1}")
        await update_checklist(callback.message, services, callback_data.page)


    @router.callback_query(ShopCB.filter(F.action == "toggle"))
    async def toggle_item(
        callback: CallbackQuery,
        callback_data: ShopCB,
        services: Services,
    ) -> None:
        if callback.message is None:
            await callback.answer("This checklist message is unavailable.", show_alert=True)
            return
        household = await services.default_household()
        item = await services.shopping.get_item(callback_data.item_id, household.id)
        if item is None:
            await callback.answer("That item is no longer on the list.", show_alert=True)
            await update_checklist(callback.message, services)
            return
        updated, changed = await services.shopping.toggle_item(
            item.id,
            household.id,
            services.now(),
            expected_status=callback_data.state or None,
        )
        if not changed:
            await callback.answer("Already up to date")
        elif updated.status == "bought":
            await callback.answer("Marked as bought")
        else:
            await callback.answer("Moved back to the list")
        await update_checklist(callback.message, services)


    @router.callback_query(ShopCB.filter(F.action == "all"))
    async def move_checked(callback: CallbackQuery, services: Services) -> None:
        if callback.message is None:
            await callback.answer("This checklist message is unavailable.", show_alert=True)
            return
        household = await services.default_household()
        moved = await services.shopping.move_bought_to_pantry(household.id, services.now())
        if not moved:
            await callback.answer("Nothing is checked yet.")
            return
        await callback.answer(f"Moved {len(moved)} item(s)")
        await update_checklist(callback.message, services)
        await callback.message.answer(moved_summary_text(moved, household.title))
        await services.action_log.log(
            household.id,
            callback.from_user.id,
            "move_to_pantry",
            {"item_ids": [result.pantry_item.id for result in moved]},
            services.now(),
        )


    @router.callback_query(ShopCB.filter(F.action == "clear_bought"))
    async def ask_clear(callback: CallbackQuery, services: Services) -> None:
        if callback.message is None:
            await callback.answer("This checklist message is unavailable.", show_alert=True)
            return
        household = await services.default_household()
        counts = await services.shopping.counts(household.id)
        if counts.bought_items == 0:
            await callback.answer("Nothing is checked yet.")
            return
        services.confirmations.put(household.id, callback.from_user.id, "shop:clear")
        await callback.answer("Confirm below")
        await callback.message.answer(
            f"Discard {counts.bought_items} checked item(s)? They will not be added to the pantry.",
            reply_markup=clear_confirm_keyboard(),
        )


    @router.callback_query(ClearConfirmCB.filter())
    async def resolve_clear(
        callback: CallbackQuery,
        callback_data: ClearConfirmCB,
        services: Services,
    ) -> None:
        confirmation = services.confirmations.take(callback.from_user.id, "shop:clear")
        if callback_data.action == "no" or confirmation is None:
            await callback.answer("Cancelled")
            if callback.message is not None:
                await _safe_edit(callback.message, "Cancelled. Nothing changed.")
            return
        count = await services.shopping.clear_bought(confirmation.household_id, services.now())
        await callback.answer(f"Discarded {count} item(s)")
        if callback.message is not None:
            await _safe_edit(callback.message, f"Discarded {count} checked item(s).")
        await refresh_stored_checklist(callback.bot, services)
        await services.action_log.log(
            confirmation.household_id,
            callback.from_user.id,
            "clear_bought",
            {"count": count},
            services.now(),
        )


    async def _safe_edit(message: Message, text: str) -> None:
        try:
            await message.edit_text(text)
        except TelegramBadRequest as exc:
            message_text = str(exc).lower()
            if "message is not modified" in message_text:
                return
            logger.info("confirmation_edit_skipped")

    return router
