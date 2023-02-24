"""Turn free-text household messages into validated pantry actions.

The LLM path is optional. When it is disabled, unavailable, times out, or
returns invalid JSON, a deterministic regex fallback handles the documented
command patterns and marks the result with source="fallback".
"""

from __future__ import annotations

import json
import math
import re
from datetime import date, timedelta
from typing import Any, Literal

from pydantic import BaseModel, Field, ValidationError

from nlp.taxonomy import (
    LOCATIONS,
    UNIT_ALIASES,
    default_location,
    infer_category,
    normalize_category,
    normalize_unit,
)
from services.llm import AsyncLLMClient, LLMError

MAX_ITEMS = 25
ACTION_TYPES = (
    "add_to_shopping_list",
    "add_pantry_item",
    "consume_item",
    "check_inventory",
)

JSON_SCHEMA_HINT = json.dumps(
    {
        "actions": [
            {
                "type": "add_to_shopping_list",
                "items": [
                    {"name": "milk", "quantity": 2, "unit": "l", "category": "dairy"}
                ],
            },
            {
                "type": "add_pantry_item",
                "items": [
                    {
                        "name": "chicken",
                        "quantity": 1,
                        "unit": "kg",
                        "category": "meat",
                        "location": "freezer",
                        "expires_on": "2025-03-14",
                    }
                ],
            },
            {"type": "consume_item", "items": [{"name": "eggs", "quantity": 2}]},
            {"type": "check_inventory", "items": [], "query": "freezer"},
        ]
    }
)

SYSTEM_PROMPT = """You convert one household message into JSON actions for a pantry bot.
Return only the JSON object, never prose.

Rules:
- Use only these action types: add_to_shopping_list, add_pantry_item, consume_item,
  check_inventory.
- Use only these categories: produce, dairy, meat, bakery, frozen, pantry, household,
  drinks, other.
- Use only these units: pcs, g, kg, ml, l, pack, bunch.
- Use only these pantry locations: fridge, freezer, pantry.
- expires_on must be an ISO date (YYYY-MM-DD) or null. Resolve weekdays and relative
  phrases against today's date given in the user message.
- Never invent products that are not implied by the message.
- Quantities must be greater than zero. At most 25 items total.
"""

WEEKDAYS = {
    "monday": 0,
    "tuesday": 1,
    "wednesday": 2,
    "thursday": 3,
    "friday": 4,
    "saturday": 5,
    "sunday": 6,
}

MONTHS = {
    "january": 1,
    "february": 2,
    "march": 3,
    "april": 4,
    "may": 5,
    "june": 6,
    "july": 7,
    "august": 8,
    "september": 9,
    "october": 10,
    "november": 11,
    "december": 12,
}

WORD_NUMBERS = {
    "a": 1.0,
    "an": 1.0,
    "one": 1.0,
    "two": 2.0,
    "three": 3.0,
    "four": 4.0,
    "five": 5.0,
    "six": 6.0,
    "seven": 7.0,
    "eight": 8.0,
    "nine": 9.0,
    "ten": 10.0,
}

_UNIT_WORDS = tuple(
    sorted(
        set(UNIT_ALIASES) | {"pcs", "g", "kg", "ml", "l", "pack", "bunch"},
        key=len,
        reverse=True,
    )
)
_UNIT_ALTERNATION = "|".join(re.escape(word) for word in _UNIT_WORDS)
_QUANTITY_PATTERN = re.compile(
    rf"^(?P<quantity>\d+(?:[.,]\d+)?)\s*"
    rf"(?:(?P<unit>{_UNIT_ALTERNATION})\b\s*)?"
    rf"(?:of\s+)?(?P<name>.+)$",
    re.IGNORECASE,
)
_ARTICLES = {"the", "a", "an", "some"}

_INVENTORY_PATTERN = re.compile(
    r"\b(?:what(?:'s| is)?\s+(?:in|left in)\s+(?:the\s+)?"
    r"|check\s+(?:the\s+)?|show\s+(?:me\s+)?(?:the\s+)?)"
    r"(?P<scope>inventory|pantry|fridge|freezer)\b"
    r"|\bwhat\s+do\s+we\s+have\b",
    re.IGNORECASE,
)
_PUT_PATTERN = re.compile(
    r"\bput\s+(?P<items>.+?)\s+(?:in|into)\s+(?:the\s+)?"
    r"(?P<location>freezer|fridge|pantry)\b"
    r"(?:\s+expir(?:y|ing|es)\s+(?P<when>.+?))?(?:[.!]|$)",
    re.IGNORECASE,
)
_BOUGHT_PATTERN = re.compile(r"\bbought\s+(?P<items>.+?)(?:[.!]|$)", re.IGNORECASE)
_CONSUME_PATTERN = re.compile(
    r"\b(?:used|consumed|finished|ate)\s+(?P<items>.+?)(?:[.!]|$)"
    r"|\bconsume\s+(?P<items2>.+?)(?:[.!]|$)",
    re.IGNORECASE,
)
_RAN_OUT_PATTERN = re.compile(
    r"\b(?P<items>[^.!?\n]+?)\s+(?:has\s+|have\s+)?(?:ran|run)\s+out\b",
    re.IGNORECASE,
)
_NEED_PATTERN = re.compile(
    r"\b(?:we\s+)?need\s+(?P<items>.+?)(?:[.!]|$)"
    r"|\badd\s+(?P<items2>.+?)\s+(?:to|on)\s+(?:the\s+)?(?:shopping\s+)?list\b"
    r"|\bbuy\s+(?P<items3>.+?)(?:[.!]|$)",
    re.IGNORECASE,
)


class ParsedItem(BaseModel):
    name: str
    quantity: float = 1.0
    unit: str = "pcs"
    category: str = "other"
    location: str | None = None
    expires_on: date | None = None


class ParsedAction(BaseModel):
    type: Literal[
        "add_to_shopping_list",
        "add_pantry_item",
        "consume_item",
        "check_inventory",
    ]
    items: list[ParsedItem] = Field(default_factory=list)
    query: str | None = None


class ParsedMessage(BaseModel):
    actions: list[ParsedAction] = Field(default_factory=list)
    source: Literal["llm", "fallback"] = "fallback"

    @property
    def is_empty(self) -> bool:
        return not self.actions


class _LLMRoot(BaseModel):
    actions: list[Any] = Field(default_factory=list)


def _first_group(match: re.Match[str], *names: str) -> str | None:
    for name in names:
        value = match.groupdict().get(name)
        if value:
            return value.strip()
    return None


def resolve_date_phrase(value: Any, today: date) -> date | None:
    """Resolve ISO dates, day-first dates, weekdays, and relative phrases."""

    if isinstance(value, date):
        return value
    if not isinstance(value, str):
        return None
    text = value.strip().lower().rstrip(".!")
    if not text:
        return None
    if text in {"today", "now"}:
        return today
    if text == "tomorrow":
        return _shift_days(today, 1)
    if text in {"next week", "in a week"}:
        return _shift_days(today, 7)
    relative = re.fullmatch(r"in\s+(\d+)\s+(day|days|week|weeks)", text)
    if relative:
        amount = int(relative.group(1))
        if relative.group(2).startswith("week"):
            amount *= 7
        return _shift_days(today, amount)
    numbered = re.fullmatch(r"(\d+)\s+(day|days|week|weeks)", text)
    if numbered:
        amount = int(numbered.group(1))
        if numbered.group(2).startswith("week"):
            amount *= 7
        return _shift_days(today, amount)
    if re.fullmatch(r"\d{4}-\d{2}-\d{2}", text):
        try:
            return date.fromisoformat(text)
        except ValueError:
            return None
    day_first = re.fullmatch(r"(\d{1,2})[./](\d{1,2})[./](\d{4})", text)
    if day_first:
        try:
            return date(int(day_first.group(3)), int(day_first.group(2)), int(day_first.group(1)))
        except ValueError:
            return None
    weekday_text = text.removeprefix("next ").removeprefix("this ").removeprefix("on ")
    if weekday_text in WEEKDAYS:
        target = WEEKDAYS[weekday_text]
        delta = (target - today.weekday()) % 7
        if text.startswith("next ") and delta == 0:
            delta = 7
        return _shift_days(today, delta)
    month_first = re.fullmatch(r"([a-z]+)\s+(\d{1,2})(?:st|nd|rd|th)?", text)
    day_first_month = re.fullmatch(r"(\d{1,2})(?:st|nd|rd|th)?\s+([a-z]+)", text)
    month_name: str | None = None
    day_number: int | None = None
    if month_first and month_first.group(1) in MONTHS:
        month_name = month_first.group(1)
        day_number = int(month_first.group(2))
    elif day_first_month and day_first_month.group(2) in MONTHS:
        month_name = day_first_month.group(2)
        day_number = int(day_first_month.group(1))
    if month_name is not None and day_number is not None:
        try:
            resolved = date(today.year, MONTHS[month_name], day_number)
        except ValueError:
            return None
        if resolved < today:
            try:
                resolved = resolved.replace(year=today.year + 1)
            except ValueError:
                return None
        return resolved
    return None


def parse_quantity(raw: Any) -> float | None:
    if isinstance(raw, bool):
        return None
    if isinstance(raw, int | float):
        value = float(raw)
    elif isinstance(raw, str):
        cleaned = raw.strip().replace(",", ".")
        try:
            value = float(cleaned)
        except ValueError:
            return None
    else:
        return None
    if not math.isfinite(value) or value <= 0 or value > 100_000:
        return None
    return value


def _shift_days(today: date, amount: int) -> date | None:
    try:
        return today + timedelta(days=amount)
    except OverflowError:
        return None


def _clean_item_name(value: Any) -> str | None:
    if not isinstance(value, str):
        return None
    cleaned = " ".join(value.split()).strip(" .,;:!?")
    while cleaned and cleaned.split(" ")[0].lower() in _ARTICLES:
        cleaned = cleaned.split(" ", 1)[1] if " " in cleaned else ""
    return cleaned or None


def _build_item(
    raw: dict[str, Any],
    today: date,
) -> ParsedItem | None:
    name = _clean_item_name(raw.get("name"))
    if name is None:
        return None
    quantity = parse_quantity(raw.get("quantity", 1.0))
    if quantity is None:
        return None
    unit = normalize_unit(raw.get("unit") if isinstance(raw.get("unit"), str) else None)
    category = normalize_category(
        raw.get("category") if isinstance(raw.get("category"), str) else None,
        name,
    )
    location: str | None = None
    if isinstance(raw.get("location"), str) and raw["location"].strip().lower() in LOCATIONS:
        location = raw["location"].strip().lower()
    expires_on: date | None = None
    if raw.get("expires_on") is not None:
        expires_on = resolve_date_phrase(raw.get("expires_on"), today)
    return ParsedItem(
        name=name[:80],
        quantity=quantity,
        unit=unit,
        category=category,
        location=location,
        expires_on=expires_on,
    )


def _split_items(raw: str) -> list[str]:
    cleaned = raw.strip().strip(".!")
    parts = re.split(r"\s*(?:,|;|\band\b|&|\+)\s*", cleaned, flags=re.IGNORECASE)
    return [part.strip(" .") for part in parts if part.strip(" .")]


def _fallback_item(raw: str, today: date) -> ParsedItem | None:
    cleaned = raw.strip()
    if not cleaned:
        return None
    words = cleaned.split()
    if words and words[0].lower() in WORD_NUMBERS:
        cleaned = f"{WORD_NUMBERS[words[0].lower()]:g} " + " ".join(words[1:])
    quantity = 1.0
    unit = "pcs"
    name = cleaned
    match = _QUANTITY_PATTERN.match(cleaned)
    if match:
        try:
            quantity = float(match.group("quantity").replace(",", "."))
        except ValueError:
            quantity = 1.0
        candidate_unit = match.group("unit")
        name = match.group("name").strip()
        if candidate_unit is not None:
            normalised = UNIT_ALIASES.get(candidate_unit.lower())
            if normalised is not None:
                unit = normalised
            else:
                name = f"{candidate_unit} {name}".strip()
    name = _clean_item_name(name)
    if name is None or not math.isfinite(quantity) or quantity <= 0 or quantity > 100_000:
        return None
    category = infer_category(name)
    return ParsedItem(
        name=name[:80],
        quantity=quantity,
        unit=unit,
        category=category,
        location=default_location(category),
        expires_on=None,
    )


def _fallback_items(raw: str, today: date, limit: int) -> list[ParsedItem]:
    items: list[ParsedItem] = []
    for candidate in _split_items(raw):
        item = _fallback_item(candidate, today)
        if item is None:
            continue
        if item.category in {"dairy", "produce", "meat", "bakery"}:
            item = item.model_copy(update={"location": "fridge"})
        items.append(item)
        if len(items) >= limit:
            break
    return items


class PantryParser:
    """Parse a message with the LLM when available, otherwise with regexes."""

    def __init__(self, llm: AsyncLLMClient | None = None, *, max_items: int = MAX_ITEMS) -> None:
        self._llm = llm
        self._max_items = max(1, min(max_items, MAX_ITEMS))

    async def parse(self, text: str, today: date, household_id: str) -> ParsedMessage:
        cleaned = " ".join((text or "").split())
        if not cleaned:
            return ParsedMessage(actions=[], source="fallback")
        if self._llm is not None:
            llm_actions: list[ParsedAction] | None = None
            try:
                payload = await self._llm.chat_json(
                    SYSTEM_PROMPT,
                    f"Today is {today.isoformat()}. Household message: {cleaned}",
                    schema_hint=JSON_SCHEMA_HINT,
                )
                llm_actions = self._validate_payload(payload, today)
            except (LLMError, ValidationError):
                llm_actions = None
            if llm_actions:
                return ParsedMessage(actions=llm_actions, source="llm")
            fallback_actions = self._fallback(cleaned, today)
            if fallback_actions:
                return ParsedMessage(actions=fallback_actions, source="fallback")
            if llm_actions is not None:
                return ParsedMessage(actions=llm_actions, source="llm")
            return ParsedMessage(actions=[], source="fallback")
        return ParsedMessage(actions=self._fallback(cleaned, today), source="fallback")

    def _validate_payload(self, payload: dict[str, Any], today: date) -> list[ParsedAction]:
        root = _LLMRoot.model_validate(payload)
        actions: list[ParsedAction] = []
        seen_items = 0
        for raw_action in root.actions:
            if not isinstance(raw_action, dict):
                continue
            action_type = raw_action.get("type")
            if action_type not in ACTION_TYPES:
                continue
            if action_type == "check_inventory":
                query = raw_action.get("query")
                actions.append(
                    ParsedAction(
                        type="check_inventory",
                        items=[],
                        query=(
                            query.strip()[:80]
                            if isinstance(query, str) and query.strip()
                            else None
                        ),
                    )
                )
                continue
            raw_items = raw_action.get("items")
            if not isinstance(raw_items, list):
                continue
            items: list[ParsedItem] = []
            for raw_item in raw_items:
                if seen_items >= self._max_items:
                    break
                if not isinstance(raw_item, dict):
                    continue
                item = _build_item(raw_item, today)
                if item is None:
                    continue
                if action_type in {"add_to_shopping_list", "consume_item"}:
                    item = item.model_copy(update={"location": None, "expires_on": None})
                else:
                    location = item.location or default_location(item.category)
                    item = item.model_copy(update={"location": location})
                items.append(item)
                seen_items += 1
            if items:
                actions.append(ParsedAction(type=action_type, items=items))
            if seen_items >= self._max_items:
                break
        return actions

    def _fallback(self, text: str, today: date) -> list[ParsedAction]:
        inventory = _INVENTORY_PATTERN.search(text)
        if inventory:
            scope = inventory.groupdict().get("scope")
            return [
                ParsedAction(
                    type="check_inventory",
                    items=[],
                    query=scope.lower() if isinstance(scope, str) else None,
                )
            ]
        put = _PUT_PATTERN.search(text)
        if put:
            location = put.group("location").lower()
            when = put.group("when")
            expiry = resolve_date_phrase(when, today) if when else None
            items = [
                item
                for raw in _split_items(put.group("items"))
                if (item := _fallback_item(raw, today)) is not None
            ]
            if items:
                adjusted = [
                    item.model_copy(update={"location": location, "expires_on": expiry})
                    for item in items[: self._max_items]
                ]
                return [ParsedAction(type="add_pantry_item", items=adjusted)]
        bought = _BOUGHT_PATTERN.search(text)
        if bought:
            items = _fallback_items(bought.group("items"), today, self._max_items)
            if items:
                return [ParsedAction(type="add_pantry_item", items=items)]
        consume = _CONSUME_PATTERN.search(text)
        if consume:
            raw_items = _first_group(consume, "items", "items2")
            items = _fallback_items(raw_items or "", today, self._max_items)
            if items:
                return [ParsedAction(type="consume_item", items=items)]
        ran_out = _RAN_OUT_PATTERN.search(text)
        if ran_out:
            items = _fallback_items(ran_out.group("items"), today, self._max_items)
            if items:
                return [ParsedAction(type="add_to_shopping_list", items=items)]
        need = _NEED_PATTERN.search(text)
        if need:
            raw_items = _first_group(need, "items", "items2", "items3")
            items = _fallback_items(raw_items or "", today, self._max_items)
            if items:
                return [ParsedAction(type="add_to_shopping_list", items=items)]
        return []
