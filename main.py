"""Process entrypoint: configuration check, polling, scheduler, and shutdown."""

from __future__ import annotations

import argparse
import asyncio
import logging
from collections.abc import Sequence

from bot.factory import create_bot, create_dispatcher, set_bot_commands
from bot.services import Services, build_services
from config import ConfigError, Settings
from db.database import Database, DatabaseError
from logging_setup import configure_logging
from scheduler.expiry_alerts import ExpiryAlertJob
from scheduler.scheduling import build_scheduler
from services.llm import AsyncLLMClient

logger = logging.getLogger("main")


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Shared household pantry Telegram bot")
    parser.add_argument(
        "--check",
        action="store_true",
        help="validate configuration and the SQLite schema, then exit without network access",
    )
    return parser


def build_services_for_runtime(
    settings: Settings,
    database: Database,
    llm: AsyncLLMClient | None,
) -> Services:
    return build_services(settings, database, llm=llm)


async def check_configuration(settings: Settings) -> int:
    settings.require_bot_token()
    if not settings.allowed_user_ids:
        raise ConfigError("ALLOWED_USER_IDS must list at least one Telegram user id")
    database = Database(settings.database_path)
    try:
        await database.initialize()
    finally:
        await database.close()
    logger.info(
        "configuration_ok",
        extra={
            "status": "ok",
            "household": settings.default_household_title,
            "timezone": settings.timezone,
            "llm": "enabled" if settings.llm_configured else "disabled",
        },
    )
    return 0


async def run(settings: Settings) -> None:
    database = Database(settings.database_path)
    await database.initialize()
    llm = AsyncLLMClient.from_settings(settings) if settings.llm_configured else None
    services = build_services_for_runtime(settings, database, llm)
    bot = create_bot(settings)
    dispatcher = create_dispatcher(services)
    await set_bot_commands(bot)
    job = ExpiryAlertJob(services, bot)
    scheduler = build_scheduler(job, settings)
    scheduler.start()
    logger.info(
        "bot_started",
        extra={
            "status": "ok",
            "household": settings.default_household_title,
            "timezone": settings.timezone,
            "llm": "enabled" if llm is not None else "disabled",
        },
    )
    try:
        await dispatcher.start_polling(bot, handle_signals=True)
    finally:
        if scheduler.running:
            scheduler.shutdown(wait=False)
        await services.close()
        await bot.session.close()
        await dispatcher.storage.close()
        await database.close()
        logger.info("bot_stopped", extra={"status": "ok"})



def main(argv: Sequence[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        settings = Settings.from_env()
    except ConfigError as exc:
        logging.basicConfig(level=logging.ERROR)
        logger.error("configuration_invalid: %s", exc)
        return 2
    configure_logging(settings.log_level, settings.log_json)
    if args.check:
        try:
            return asyncio.run(check_configuration(settings))
        except (ConfigError, DatabaseError, OSError) as exc:
            logger.error("configuration_check_failed: %s", exc)
            return 2
    try:
        asyncio.run(run(settings))
    except KeyboardInterrupt:
        logger.info("interrupted", extra={"status": "ok"})
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
