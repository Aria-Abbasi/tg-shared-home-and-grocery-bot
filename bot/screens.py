"""Reusable screen builders shared by commands, menu buttons, and jobs."""

from __future__ import annotations

import logging

from aiogram import Bot
from aiogram.exceptions import TelegramAPIError, TelegramBadRequest
from aiogram.types import InlineKeyboardMarkup, Message

from bot.keyboards import (
    checklist_keyboard,
    expiry_keyboard,
    menu_keyboard,
    pantry_keyboard,
)
from bot.render import (
    checklist_text,
    expiry_card_text,
    household_text,
    pantry_text,
    stats_text,
)
from bot.services import Services
from db.models import Household

logger = logging.getLogger(__name__)
MAX_EXPIRY_CARDS = 10


async def _checklist_payload(
    services: Services, page: int
) -> tuple[Household, list, str, InlineKeyboardMarkup]:
    household = await services.default_household()
    items = await services.shopping.list_active(household.id)
    text, page_items, current, pages = checklist_text(household, items, page)
    markup = checklist_keyboard(items, page_items, current, pages)
    return household, items, text, markup


async def send_checklist(target: Message, services: Services, page: int = 0) -> Message | None:
    household, _items, text, markup = await _checklist_payload(services, page)
    stored = await services.group_messages.get_message(household.id, "checklist")
    if stored is not None and stored.chat_id != target.chat.id:
        try:
            await target.bot.delete_message(
                chat_id=stored.chat_id,
                message_id=stored.message_id,
            )
        except TelegramAPIError:
            logger.info(
                "checklist_retire_failed",
                extra={"household_id": household.id, "chat_id": stored.chat_id},
            )
    if stored is not None and stored.chat_id == target.chat.id:
        try:
            await target.bot.edit_message_text(
                chat_id=stored.chat_id,
                message_id=stored.message_id,
                text=text,
                reply_markup=markup,
            )
        except TelegramBadRequest as exc:
            if "message is not modified" in str(exc).lower():
                await services.remember_checklist(
                    household.id, stored.chat_id, stored.message_id
                )
                return None
        else:
            await services.remember_checklist(household.id, stored.chat_id, stored.message_id)
            return None
    sent = await target.answer(text, reply_markup=markup)
    await services.remember_checklist(household.id, target.chat.id, sent.message_id)
    return sent


async def update_checklist(target: Message, services: Services, page: int = 0) -> None:
    """Edit the checklist message in place, tolerating no-op and deleted messages."""

    _, _, text, markup = await _checklist_payload(services, page)
    try:
        await target.edit_text(text, reply_markup=markup)
    except TelegramBadRequest as exc:
        message = str(exc).lower()
        if "message is not modified" in message:
            return
        if "message to edit not found" in message or "message can't be edited" in message:
            await send_checklist(target, services, page)
            return
        raise


async def refresh_stored_checklist(bot: Bot, services: Services) -> None:
    household, _, text, markup = await _checklist_payload(services, 0)
    stored = await services.group_messages.get_message(household.id, "checklist")
    if stored is None:
        return
    try:
        await bot.edit_message_text(
            chat_id=stored.chat_id,
            message_id=stored.message_id,
            text=text,
            reply_markup=markup,
        )
    except TelegramBadRequest as exc:
        message = str(exc).lower()
        if "message is not modified" in message:
            return
        logger.info("checklist_refresh_skipped", extra={"household_id": household.id})


async def send_pantry(target: Message, services: Services, page: int = 0) -> Message:
    household = await services.default_household()
    today = services.today
    items = await services.pantry.list_active(household.id)
    summary = await services.pantry.inventory_summary(
        household.id, today, services.settings.expiry_window_days
    )
    text, page_items, current, pages = pantry_text(
        household,
        items,
        page,
        summary,
        today,
        services.settings.expiry_window_days,
    )
    return await target.answer(
        text,
        reply_markup=pantry_keyboard(page_items, current, pages),
    )


async def edit_pantry_view(target: Message, services: Services, page: int = 0) -> None:
    household = await services.default_household()
    today = services.today
    items = await services.pantry.list_active(household.id)
    summary = await services.pantry.inventory_summary(
        household.id, today, services.settings.expiry_window_days
    )
    text, page_items, current, pages = pantry_text(
        household,
        items,
        page,
        summary,
        today,
        services.settings.expiry_window_days,
    )
    try:
        await target.edit_text(
            text,
            reply_markup=pantry_keyboard(page_items, current, pages),
        )
    except TelegramBadRequest as exc:
        message = str(exc).lower()
        if "message is not modified" in message:
            return
        raise


async def send_expiring(target: Message, services: Services) -> int:
    household = await services.default_household()
    today = services.today
    window = services.settings.expiry_window_days
    items = await services.pantry.expiring_within(household.id, window, today)
    if not items:
        await target.answer(
            f"Nothing expires within {window} days. {expiry_hint()}",
            reply_markup=menu_keyboard(),
        )
        return 0
    shown = items[:MAX_EXPIRY_CARDS]
    for item in shown:
        await target.answer(
            expiry_card_text(item, today),
            reply_markup=expiry_keyboard(item.id),
        )
    if len(items) > len(shown):
        await target.answer(f"{len(items) - len(shown)} more item(s) expire later in the window.")
    return len(shown)


def expiry_hint() -> str:
    return "Open /pantry to review dates."


async def send_stats(target: Message, services: Services) -> Message:
    household = await services.default_household()
    counts = await services.shopping.counts(household.id)
    summary = await services.pantry.inventory_summary(
        household.id, services.today, services.settings.expiry_window_days
    )
    members = await services.households.members(household.id)
    return await target.answer(
        stats_text(
            household,
            len(members),
            counts.open_items,
            counts.bought_items,
            summary,
        )
    )


async def send_household(target: Message, services: Services) -> Message:
    household = await services.default_household()
    members = await services.households.members(household.id)
    return await target.answer(household_text(household, members))
