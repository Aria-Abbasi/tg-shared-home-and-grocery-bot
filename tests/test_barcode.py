"""Barcode validation, cache-first lookup, and graceful decoder failure."""

from __future__ import annotations

from tests.conftest import NOW
from vision.barcodes import BarcodeService, normalize_barcode

EAN13 = "4006381333931"
UPC_A = "036000291452"
EAN8 = "96385074"
INVALID_CHECKSUM = "4006381333932"


class FakeDecoder:
    def __init__(self, value: str | None) -> None:
        self.value = value
        self.calls = 0

    def decode(self, image: bytes) -> str | None:
        self.calls += 1
        return self.value


async def test_cache_hit_returns_product(services) -> None:
    await services.barcodes.upsert(EAN13, "Pasta", "Barilla", "pantry", NOW)
    decoder = FakeDecoder(EAN13)
    service = BarcodeService(services.barcodes, decoder)

    result = await service.scan(b"image-bytes")

    assert result.ok is True
    assert result.barcode == EAN13
    assert result.name == "Pasta"
    assert result.brand == "Barilla"
    assert result.category == "pantry"
    assert result.source == "cache"
    assert decoder.calls == 1


async def test_cache_miss_reports_barcode_then_remembers(services) -> None:
    decoder = FakeDecoder(EAN13)
    service = BarcodeService(services.barcodes, decoder)

    miss = await service.scan(b"image-bytes")
    assert miss.ok is False
    assert miss.reason == "not_in_cache"
    assert miss.barcode == EAN13
    assert (await service.lookup_code(EAN13)).ok is False

    await service.remember(EAN13, "Pasta", None, "pantry", NOW)
    hit = await service.lookup_code(EAN13)
    assert hit.ok is True
    assert hit.name == "Pasta"
    assert hit.source == "cache"


async def test_decoder_unavailable_invalid_and_unreadable_codes(services) -> None:
    unavailable = BarcodeService(services.barcodes, None)
    missing_decoder = await unavailable.scan(b"image-bytes")
    assert missing_decoder.ok is False
    assert missing_decoder.reason == "decoder_unavailable"

    invalid = await BarcodeService(services.barcodes, FakeDecoder(INVALID_CHECKSUM)).scan(b"x")
    assert invalid.reason == "invalid_code"
    assert invalid.barcode == INVALID_CHECKSUM

    unreadable = await BarcodeService(services.barcodes, FakeDecoder(None)).scan(b"x")
    assert unreadable.reason == "no_barcode"
    empty = await BarcodeService(services.barcodes, FakeDecoder("")).scan(b"x")
    assert empty.reason == "no_barcode"

    assert normalize_barcode(EAN13) == EAN13
    assert normalize_barcode(UPC_A) == UPC_A
    assert normalize_barcode(EAN8) == EAN8
    assert normalize_barcode(INVALID_CHECKSUM) is None
    assert normalize_barcode("abc") is None
    assert normalize_barcode("12345") is None
