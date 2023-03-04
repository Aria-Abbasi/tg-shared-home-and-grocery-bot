"""Inline keyboards. Every button maps to a handler that performs real work."""

from __future__ import annotations

from aiogram.types import InlineKeyboardMarkup
from aiogram.utils.keyboard import InlineKeyboardBuilder

from bot.callbacks import (
    AddCB,
    ClearConfirmCB,
    ConfirmCB,
    ExpiryCB,
    FlowCB,
    MenuCB,
    NavCB,
    PantryCB,
    ShopCB,
)
from bot.render import clip, quantity_text
from db.models import PantryItem, ShoppingItem
from nlp.taxonomy import CATEGORIES, LOCATIONS, category_label


def _nav(builder: InlineKeyboardBuilder, page: int, pages: int, screen: str) -> None:
    if pages <= 1:
        return
    if page > 0:
        builder.button(
            text="◀",
            callback_data=NavCB(action="page", page=page - 1, screen=screen).pack(),
        )
    builder.button(
        text=f"{page + 1}/{pages}",
        callback_data=NavCB(action="page", page=page, screen=screen).pack(),
    )
    if page < pages - 1:
        builder.button(
            text="▶",
            callback_data=NavCB(action="page", page=page + 1, screen=screen).pack(),
        )


def checklist_keyboard(
    items: list[ShoppingItem],
    page_items: list[ShoppingItem],
    page: int,
    pages: int,
) -> InlineKeyboardMarkup:
    builder = InlineKeyboardBuilder()
    for item in page_items:
        mark = "✅" if item.status == "bought" else "☐"
        label = f"{mark} {quantity_text(item.quantity, item.unit)}{item.name}"
        builder.button(
            text=clip(label, 58),
            callback_data=ShopCB(action="toggle", item_id=item.id, state=item.status).pack(),
        )
    bought = sum(1 for item in items if item.status == "bought")
    if bought:
        builder.button(text="📦 Move checked to pantry", callback_data=ShopCB(action="all").pack())
        builder.button(
            text="🧹 Discard checked",
            callback_data=ShopCB(action="clear_bought").pack(),
        )
    _nav(builder, page, pages, "shop")
    builder.adjust(1)
    return builder.as_markup()


def pantry_keyboard(
    page_items: list[PantryItem],
    page: int,
    pages: int,
) -> InlineKeyboardMarkup:
    builder = InlineKeyboardBuilder()
    for item in page_items:
        builder.button(
            text=clip(f"Use {item.name}", 30),
            callback_data=PantryCB(action="consume", item_id=item.id).pack(),
        )
        builder.button(
            text="Extend 3d",
            callback_data=PantryCB(action="extend", item_id=item.id).pack(),
        )
    _nav(builder, page, pages, "pantry")
    if page_items:
        builder.adjust(2)
    return builder.as_markup()


def expiry_keyboard(item_id: str) -> InlineKeyboardMarkup:
    builder = InlineKeyboardBuilder()
    builder.button(
        text="✅ Consumed",
        callback_data=ExpiryCB(action="consume", item_id=item_id).pack(),
    )
    builder.button(
        text="⏳ Extend 3d",
        callback_data=ExpiryCB(action="extend", item_id=item_id).pack(),
    )
    builder.button(
        text="🛒 Add to shopping list",
        callback_data=ExpiryCB(action="restock", item_id=item_id).pack(),
    )
    builder.adjust(3)
    return builder.as_markup()


def pending_keyboard(token: str) -> InlineKeyboardMarkup:
    builder = InlineKeyboardBuilder()
    builder.button(text="✅ Apply all", callback_data=AddCB(action="apply", token=token).pack())
    builder.button(text="✖ Discard", callback_data=AddCB(action="discard", token=token).pack())
    builder.adjust(2)
    return builder.as_markup()


def empty_keyboard() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[])


def confirm_keyboard() -> InlineKeyboardMarkup:
    builder = InlineKeyboardBuilder()
    builder.button(text="Yes, do it", callback_data=ConfirmCB(action="yes").pack())
    builder.button(text="Cancel", callback_data=ConfirmCB(action="no").pack())
    builder.adjust(2)
    return builder.as_markup()


def clear_confirm_keyboard() -> InlineKeyboardMarkup:
    builder = InlineKeyboardBuilder()
    builder.button(text="Yes, discard", callback_data=ClearConfirmCB(action="yes").pack())
    builder.button(text="Cancel", callback_data=ClearConfirmCB(action="no").pack())
    builder.adjust(2)
    return builder.as_markup()


def menu_keyboard() -> InlineKeyboardMarkup:
    builder = InlineKeyboardBuilder()
    builder.button(text="🛒 Shopping list", callback_data=MenuCB(action="list").pack())
    builder.button(text="🧺 Pantry", callback_data=MenuCB(action="pantry").pack())
    builder.button(text="⏳ Expiring", callback_data=MenuCB(action="expiring").pack())
    builder.button(text="📊 Stats", callback_data=MenuCB(action="stats").pack())
    builder.adjust(2, 2)
    return builder.as_markup()


def category_keyboard() -> InlineKeyboardMarkup:
    builder = InlineKeyboardBuilder()
    for category in CATEGORIES:
        builder.button(
            text=category_label(category),
            callback_data=FlowCB(step="category", value=category).pack(),
        )
    builder.adjust(3)
    return builder.as_markup()


def location_keyboard() -> InlineKeyboardMarkup:
    builder = InlineKeyboardBuilder()
    for location in LOCATIONS:
        builder.button(
            text=location.capitalize(),
            callback_data=FlowCB(step="location", value=location).pack(),
        )
    builder.adjust(3)
    return builder.as_markup()
