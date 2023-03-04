"""Commands available everywhere plus the inline menu."""

from __future__ import annotations

from aiogram import F, Router
from aiogram.filters import Command, CommandStart
from aiogram.fsm.context import FSMContext
from aiogram.types import CallbackQuery, Message

from bot.callbacks import MenuCB
from bot.keyboards import menu_keyboard
from bot.render import help_text, start_text
from bot.screens import (
    send_checklist,
    send_expiring,
    send_household,
    send_pantry,
    send_stats,
)
from bot.services import Services


def build_router() -> Router:
    router = Router(name="common")



    @router.message(CommandStart())
    async def cmd_start(message: Message, services: Services) -> None:
        if message.from_user is None:
            return
        household = await services.household_for(message.from_user.id)
        members = await services.households.members(household.id)
        await message.answer(
            start_text(household, len(members)),
            reply_markup=menu_keyboard(),
        )


    @router.message(Command("help"))
    async def cmd_help(message: Message) -> None:
        await message.answer(help_text(), reply_markup=menu_keyboard())


    @router.message(Command("cancel"))
    async def cmd_cancel(message: Message, state: FSMContext, services: Services) -> None:
        await state.clear()
        if message.from_user is not None:
            services.confirmations.clear(message.from_user.id)
        await message.answer(
            "Cancelled. Nothing is waiting for input.", reply_markup=menu_keyboard()
        )


    @router.message(Command("household"))
    async def cmd_household(message: Message, services: Services) -> None:
        if message.from_user is None:
            return
        await services.household_for(message.from_user.id)
        await send_household(message, services)


    @router.message(Command("stats"))
    async def cmd_stats(message: Message, services: Services) -> None:
        if message.from_user is None:
            return
        await services.household_for(message.from_user.id)
        await send_stats(message, services)


    @router.callback_query(MenuCB.filter(F.action == "list"))
    async def menu_list(callback: CallbackQuery, services: Services) -> None:
        await callback.answer("Opening the list")
        if callback.message is not None:
            await send_checklist(callback.message, services)


    @router.callback_query(MenuCB.filter(F.action == "pantry"))
    async def menu_pantry(callback: CallbackQuery, services: Services) -> None:
        await callback.answer("Opening the pantry")
        if callback.message is not None:
            await send_pantry(callback.message, services)


    @router.callback_query(MenuCB.filter(F.action == "expiring"))
    async def menu_expiring(callback: CallbackQuery, services: Services) -> None:
        await callback.answer("Checking expiry dates")
        if callback.message is not None:
            await send_expiring(callback.message, services)


    @router.callback_query(MenuCB.filter(F.action == "stats"))
    async def menu_stats(callback: CallbackQuery, services: Services) -> None:
        await callback.answer("Counting")
        if callback.message is not None:
            await send_stats(callback.message, services)


    @router.callback_query(MenuCB.filter())
    async def menu_unknown(callback: CallbackQuery) -> None:
        await callback.answer("That menu item is not available.", show_alert=True)

    return router
