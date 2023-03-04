"""Allowlist access control and service injection."""

from __future__ import annotations

import logging
from typing import Any

from aiogram import BaseMiddleware
from aiogram.types import CallbackQuery, Message, TelegramObject

from bot.services import Services

logger = logging.getLogger(__name__)

DENIED_TEXT = (
    "This pantry bot is private. Ask the operator to add your Telegram id to ALLOWED_USER_IDS."
)


class AccessMiddleware(BaseMiddleware):
    """Reject unknown users and attach the shared Services container."""

    def __init__(self, services: Services) -> None:
        self._services = services

    async def __call__(
        self,
        handler: Any,
        event: TelegramObject,
        data: dict[str, Any],
    ) -> Any:
        user = data.get("event_from_user")
        if user is None or user.is_bot:
            return None
        if not self._services.settings.is_user_allowed(user.id):
            logger.warning("access_denied", extra={"user_id": user.id})
            if isinstance(event, CallbackQuery):
                await event.answer(DENIED_TEXT, show_alert=True)
            elif isinstance(event, Message) and event.chat.type == "private":
                await event.answer(DENIED_TEXT)
            return None
        data["services"] = self._services
        return await handler(event, data)
