"""Daily expiry alert job with per-item, per-local-day idempotency."""

from __future__ import annotations

import logging
from datetime import datetime

from aiogram import Bot
from aiogram.exceptions import TelegramAPIError

from bot.keyboards import expiry_keyboard
from bot.render import expiry_card_text
from bot.services import Services

logger = logging.getLogger(__name__)


class ExpiryAlertJob:
    """Post one card per expiring item and audit successful sends.

    A claim row is inserted in job_dedupe before the send. The key includes the
    date in the household time zone, so the dedupe boundary follows TZ rather
    than the UTC calendar day. If Telegram delivers an error, the claim is
    released so the next run in the same local day can retry.
    """

    def __init__(self, services: Services, bot: Bot) -> None:
        self._services = services
        self._bot = bot

    async def run(self, now: datetime | None = None) -> int:
        services = self._services
        current = now or services.now()
        today = services.local_today(current)
        local_day = today.isoformat()
        sent = 0
        households = await services.households.list_households()
        for household in households:
            items = await services.pantry.expiring_within(
                household.id,
                services.settings.expiry_window_days,
                today,
            )
            if not items:
                continue
            chat_id = await services.resolve_chat_id(household.id)
            if chat_id is None:
                logger.info(
                    "expiry_alert_no_chat",
                    extra={"household_id": household.id},
                )
                continue
            for item in items:
                claim_key = f"expiry-alert:{item.id}:{local_day}"
                claimed = await services.action_log.claim(
                    claim_key,
                    household.id,
                    "expiry_alert",
                    current,
                )
                if not claimed:
                    continue
                try:
                    await self._bot.send_message(
                        chat_id,
                        expiry_card_text(item, today),
                        reply_markup=expiry_keyboard(item.id),
                    )
                except TelegramAPIError:
                    await services.action_log.release(claim_key)
                    logger.warning(
                        "expiry_alert_send_failed",
                        exc_info=True,
                        extra={"item_id": item.id, "household_id": household.id},
                    )
                    continue
                except Exception:
                    await services.action_log.release(claim_key)
                    logger.exception(
                        "expiry_alert_unexpected_failure",
                        extra={"item_id": item.id, "household_id": household.id},
                    )
                    continue
                try:
                    await services.action_log.log(
                        household.id,
                        0,
                        "expiry_alert",
                        {
                            "item_id": item.id,
                            "day": local_day,
                            "dedupe_key": claim_key,
                        },
                        current,
                    )
                except Exception:
                    logger.exception(
                        "expiry_alert_audit_failed",
                        extra={"item_id": item.id, "household_id": household.id},
                    )
                sent += 1
        logger.info("expiry_alert_run_complete", extra={"action": "expiry_alert"})
        return sent
