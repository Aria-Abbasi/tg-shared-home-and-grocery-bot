"""Barcode photo intake and product-name follow-up."""

from __future__ import annotations

import logging

from aiogram import Router
from aiogram.filters import Command, StateFilter
from aiogram.fsm.context import FSMContext
from aiogram.types import Message

from bot.render import esc
from bot.services import Services
from bot.states import Scan
from db.pantry_store import StoreError
from nlp.taxonomy import default_location, infer_category

logger = logging.getLogger(__name__)
def build_router() -> Router:
    router = Router(name="scan")


    REASON_TEXT = {
        "decoder_unavailable": (
            "Barcode decoding is not available on this host. "
            "Send the product name and I will add it."
        ),
        "no_barcode": "I could not find a readable barcode in that photo. Send the product name.",
        "invalid_code": (
            "That barcode failed the EAN/UPC checksum, so I will not store it. "
            "Send the product name."
        ),
        "decode_failed": "The decoder failed on that image. Send the product name.",
        "not_in_cache": (
            "The barcode is valid but not in the local catalog yet. "
            "Send the product name and I will remember it."
        ),
    }


    @router.message(Command("scan"))
    async def cmd_scan(message: Message, state: FSMContext) -> None:
        await state.clear()
        await state.set_state(Scan.awaiting_photo)
        await message.answer(
            "Send a photo of the product barcode. I add it to the pantry with quantity 1 pcs. "
            "/cancel to stop."
        )


    @router.message(StateFilter(Scan.awaiting_photo))
    async def scan_photo(message: Message, state: FSMContext, services: Services) -> None:
        if not message.photo:
            await message.answer("Send a barcode photo, or /cancel.")
            return
        try:
            image = await services.photo_loader(message.bot, message)
        except Exception:
            logger.warning("photo_download_failed", exc_info=True)
            await message.answer("I could not download that photo. Try again or /cancel.")
            return
        result = await services.scanner.scan(image)
        if result.ok and result.name:
            await state.clear()
            await _add_product(message, services, result.name, result.category, result.barcode)
            return
        await state.update_data(barcode=result.barcode if result.reason == "not_in_cache" else None)
        await state.set_state(Scan.awaiting_name)
        reason = REASON_TEXT.get(
            result.reason or "", "I could not identify that product. Send the product name."
        )
        await message.answer(reason)


    @router.message(StateFilter(Scan.awaiting_name))
    async def scan_product_name(
        message: Message,
        state: FSMContext,
        services: Services,
    ) -> None:
        text = (message.text or "").strip()
        if not text or text.startswith("/") or len(text) > 80:
            await message.answer("Send the product name up to 80 characters, or /cancel.")
            return
        data = await state.get_data()
        barcode = data.get("barcode")
        name = " ".join(text.split())
        category = infer_category(name)
        if isinstance(barcode, str) and barcode:
            await services.scanner.remember(barcode, name, None, category, services.now())
        await state.clear()
        resolved_barcode = barcode if isinstance(barcode, str) else None
        await _add_product(message, services, name, category, resolved_barcode)


    async def _add_product(
        message: Message,
        services: Services,
        name: str,
        category: str | None,
        barcode: str | None,
    ) -> None:
        if message.from_user is None:
            return
        household = await services.household_for(message.from_user.id)
        resolved_category = category or infer_category(name)
        try:
            item = await services.pantry.add_item(
                household.id,
                name,
                1,
                "pcs",
                resolved_category,
                default_location(resolved_category),
                None,
                barcode,
                services.now(),
            )
        except StoreError as exc:
            await message.answer(f"I could not store that item: {esc(exc)}")
            return
        barcode_note = f" Barcode {item.barcode}." if item.barcode else ""
        await message.answer(
            f"✅ Added <b>{esc(item.name)}</b> to the {esc(item.location)} as 1 pcs."
            f"{esc(barcode_note)}"
        )

    return router
