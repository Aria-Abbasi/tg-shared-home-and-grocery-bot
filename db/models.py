"""Typed row objects returned by the repositories."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime


@dataclass(frozen=True, slots=True)
class Household:
    id: str
    title: str
    created_at: datetime


@dataclass(frozen=True, slots=True)
class HouseholdMember:
    household_id: str
    user_id: int
    role: str
    joined_at: datetime


@dataclass(frozen=True, slots=True)
class ShoppingItem:
    id: str
    household_id: str
    name: str
    quantity: float
    unit: str
    category: str
    status: str
    added_by: int
    created_at: datetime
    bought_at: datetime | None
    pantry_item_id: str | None

@dataclass(frozen=True, slots=True)
class PantryItem:
    id: str
    household_id: str
    name: str
    quantity: float
    unit: str
    category: str
    location: str
    expires_on: date | None
    barcode: str | None
    created_at: datetime
    consumed_at: datetime | None

    @property
    def is_consumed(self) -> bool:
        return self.consumed_at is not None


@dataclass(frozen=True, slots=True)
class BarcodeEntry:
    barcode: str
    name: str
    brand: str | None
    category: str
    updated_at: datetime


@dataclass(frozen=True, slots=True)
class GroupMessage:
    household_id: str
    chat_id: int
    message_id: int
    kind: str
    updated_at: datetime


@dataclass(frozen=True, slots=True)
class ActionLogEntry:
    id: int
    household_id: str
    user_id: int
    action: str
    payload: dict
    created_at: datetime


@dataclass(frozen=True, slots=True)
class ShoppingCounts:
    open_items: int
    bought_items: int


@dataclass(frozen=True, slots=True)
class MoveResult:
    shopping_item: ShoppingItem
    pantry_item: PantryItem


@dataclass(frozen=True, slots=True)
class InventorySummary:
    total_items: int
    by_category: dict[str, int]
    by_location: dict[str, int]
    expiring_items: int
    consumed_items: int


def format_quantity(quantity: float) -> str:
    """Render a REAL quantity without a trailing .0."""

    if abs(quantity - round(quantity)) < 1e-9:
        return str(round(quantity))
    return f"{quantity:.2f}".rstrip("0").rstrip(".")
