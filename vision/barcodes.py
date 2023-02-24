"""Barcode decoding and cache-first product lookup.

pyzbar and Pillow are optional. When they are missing or decoding fails, the
service returns a typed failure so the bot can ask for the product name instead
of crashing.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from io import BytesIO
from typing import Protocol

from db.models import BarcodeEntry
from db.pantry_store import BarcodeCache

BARCODE_LENGTHS = frozenset({8, 12, 13})
SUPPORTED_TYPES = frozenset({"EAN13", "EAN8", "UPCA"})


class BarcodeDecoder(Protocol):
    """Anything that can read one barcode from image bytes."""

    def decode(self, image: bytes) -> str | None: ...


@dataclass(frozen=True, slots=True)
class BarcodeResult:
    ok: bool
    barcode: str | None = None
    name: str | None = None
    brand: str | None = None
    category: str | None = None
    source: str | None = None
    reason: str | None = None


def _checksum_valid(code: str) -> bool:
    digits = [int(character) for character in code]
    check = digits[-1]
    total = 0
    for index, digit in enumerate(reversed(digits[:-1])):
        total += digit * (3 if index % 2 == 0 else 1)
    return (10 - total % 10) % 10 == check


def normalize_barcode(raw: str | None) -> str | None:
    """Validate and return an EAN-8, UPC-A, or EAN-13 code."""

    if not isinstance(raw, str):
        return None
    code = raw.strip()
    if not code.isdigit() or len(code) not in BARCODE_LENGTHS:
        return None
    if not _checksum_valid(code):
        return None
    return code


class PyzbarDecoder:
    """pyzbar-backed decoder that degrades gracefully when the library is absent."""

    def decode(self, image: bytes) -> str | None:
        if not image:
            return None
        try:
            from pyzbar.pyzbar import decode as decode_image
        except Exception:
            return None
        try:
            from PIL import Image
        except Exception:
            return None
        try:
            with Image.open(BytesIO(image)) as picture:
                results = decode_image(picture)
        except Exception:
            return None
        for result in results:
            if result.type in SUPPORTED_TYPES:
                try:
                    return result.data.decode("ascii")
                except UnicodeDecodeError:
                    continue
        return None


class BarcodeService:
    """Decode an image, validate the code, then consult the local cache."""

    def __init__(self, cache: BarcodeCache, decoder: BarcodeDecoder | None = None) -> None:
        self._cache = cache
        self._decoder = decoder

    async def scan(self, image: bytes) -> BarcodeResult:
        if self._decoder is None:
            return BarcodeResult(ok=False, reason="decoder_unavailable")
        try:
            raw = self._decoder.decode(image)
        except Exception:
            return BarcodeResult(ok=False, reason="decode_failed")
        if not raw:
            return BarcodeResult(ok=False, reason="no_barcode")
        code = normalize_barcode(raw)
        if code is None:
            return BarcodeResult(ok=False, barcode=raw[:32], reason="invalid_code")
        return await self.lookup_code(code)

    async def lookup_code(self, code: str) -> BarcodeResult:
        entry = await self._cache.get(code)
        if entry is None:
            return BarcodeResult(ok=False, barcode=code, reason="not_in_cache")
        return BarcodeResult(
            ok=True,
            barcode=code,
            name=entry.name,
            brand=entry.brand,
            category=entry.category,
            source="cache",
        )

    async def remember(
        self,
        code: str,
        name: str,
        brand: str | None,
        category: str,
        now: datetime,
    ) -> BarcodeEntry:
        return await self._cache.upsert(code, name, brand, category, now)
