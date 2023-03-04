"""Fallback handlers: re-prompt inside a flow, explain outside one."""

from __future__ import annotations

from aiogram import Router
from aiogram.fsm.context import FSMContext
from aiogram.types import CallbackQuery, Message

from bot.keyboards import menu_keyboard


def build_router() -> Router:
    router = Router()
    router.name = "fallback"


    STATE_PROMPT = (
        "That value does not fit this step. Retype it, use the buttons above, or /cancel."
    )
    UNKNOWN_PROMPT = (
        "I did not understand that. Use /list for the checklist, /add milk and eggs ran out, "
        "/pantry for stock, or /help for everything else."
    )


    @router.message()
    async def unknown_message(message: Message, state: FSMContext) -> None:
        current = await state.get_state()
        if current is not None:
            await message.answer(STATE_PROMPT)
            return
        await message.answer(UNKNOWN_PROMPT, reply_markup=menu_keyboard())


    @router.callback_query()
    async def unknown_callback(callback: CallbackQuery) -> None:
        await callback.answer("That control has expired. Reopen the screen.")

    return router
