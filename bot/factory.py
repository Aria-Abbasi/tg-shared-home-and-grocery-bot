"""Bot and Dispatcher composition: routers, middleware, commands, error handling."""

from __future__ import annotations

import logging

from aiogram import Bot, Dispatcher
from aiogram.client.default import DefaultBotProperties
from aiogram.enums import ParseMode
from aiogram.exceptions import TelegramAPIError
from aiogram.types import BotCommand, ErrorEvent

from bot.handlers import add, common, fallback, pantry, scan, shopping
from bot.middlewares import AccessMiddleware
from bot.services import Services

logger = logging.getLogger(__name__)

ERROR_TEXT = "Something went wrong while handling that. Nothing was changed twice; try again."

BOT_COMMANDS: tuple[BotCommand, ...] = (
    BotCommand(command="start", description="Welcome and quick actions"),
    BotCommand(command="help", description="How the pantry bot works"),
    BotCommand(command="list", description="Live shared shopping checklist"),
    BotCommand(command="add", description="Add items from text or step by step"),
    BotCommand(command="shop", description="Open the shopping checklist"),
    BotCommand(command="pantry", description="Pantry, fridge, and freezer stock"),
    BotCommand(command="expiring", description="Items close to expiry"),
    BotCommand(command="scan", description="Add a product from a barcode photo"),
    BotCommand(command="household", description="Household members"),
    BotCommand(command="stats", description="List and stock statistics"),
    BotCommand(command="cancel", description="Cancel the current input"),
)


def create_bot(settings) -> Bot:
    return Bot(
        token=settings.require_bot_token(),
        default=DefaultBotProperties(parse_mode=ParseMode.HTML),
    )


async def set_bot_commands(bot: Bot) -> None:
    await bot.set_my_commands(list(BOT_COMMANDS))


async def handle_error(event: ErrorEvent) -> bool:
    update = event.update
    logger.error(
        "update_failed",
        exc_info=(type(event.exception), event.exception, event.exception.__traceback__),
        extra={"status": "error"},
    )
    try:
        if update.callback_query is not None:
            await update.callback_query.answer(ERROR_TEXT, show_alert=True)
        elif update.message is not None:
            await update.message.answer(ERROR_TEXT)
    except TelegramAPIError:
        logger.warning("error_notification_failed", extra={"status": "error"})
    return True


def create_dispatcher(services: Services) -> Dispatcher:
    dispatcher = Dispatcher()
    access = AccessMiddleware(services)
    dispatcher.message.outer_middleware(access)
    dispatcher.callback_query.outer_middleware(access)
    dispatcher.include_router(common.build_router())
    dispatcher.include_router(shopping.build_router())
    dispatcher.include_router(pantry.build_router())
    dispatcher.include_router(add.build_router())
    dispatcher.include_router(scan.build_router())
    dispatcher.include_router(fallback.build_router())
    dispatcher.errors.register(handle_error)
    logger.info("dispatcher_ready", extra={"status": "ok"})
    return dispatcher
