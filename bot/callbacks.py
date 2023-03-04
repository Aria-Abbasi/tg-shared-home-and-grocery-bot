"""Typed CallbackData factories.

Raw callback strings are never split by hand; aiogram unpacks each factory with
its declared fields and handlers filter on semantic actions.
"""

from __future__ import annotations

from aiogram.filters.callback_data import CallbackData


class ShopCB(CallbackData, prefix="shop"):
    action: str
    item_id: str = ""
    state: str = ""


class PantryCB(CallbackData, prefix="pantry"):
    action: str
    item_id: str


class ExpiryCB(CallbackData, prefix="expiry"):
    action: str
    item_id: str


class AddCB(CallbackData, prefix="add"):
    action: str
    token: str


class NavCB(CallbackData, prefix="nav"):
    action: str
    page: int
    screen: str = "shop"


class ConfirmCB(CallbackData, prefix="confirm"):
    action: str


class ClearConfirmCB(CallbackData, prefix="clear"):
    action: str


class MenuCB(CallbackData, prefix="menu"):
    action: str


class FlowCB(CallbackData, prefix="flow"):
    step: str
    value: str
