"""Finite-state machine states for multi-step input."""

from __future__ import annotations

from aiogram.fsm.state import State, StatesGroup


class AddItem(StatesGroup):
    """Manual pantry entry: name, quantity, category, location, expiry, confirm."""

    name = State()
    quantity = State()
    category = State()
    location = State()
    expiry = State()
    confirm = State()


class Consume(StatesGroup):
    """An item is selected by a button; the next message carries the quantity."""

    quantity = State()


class Scan(StatesGroup):
    """Barcode photo upload, then a product name when the code is unknown."""

    awaiting_photo = State()
    awaiting_name = State()
