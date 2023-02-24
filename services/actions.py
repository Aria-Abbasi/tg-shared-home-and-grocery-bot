"""Apply validated parser actions against the household stores."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from typing import TYPE_CHECKING

from db.models import PantryItem, ShoppingItem, format_quantity
from nlp.pantry_parser import ParsedAction, ParsedItem
from nlp.taxonomy import LOCATIONS, default_location

if TYPE_CHECKING:
    from bot.services import Services


@dataclass(slots=True)
class ActionResult:
    shopping_added: list[ShoppingItem] = field(default_factory=list)
    pantry_added: list[PantryItem] = field(default_factory=list)
    consumed: list[PantryItem] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)

    @property
    def totals(self) -> tuple[int, int, int]:
        return (len(self.shopping_added), len(self.pantry_added), len(self.consumed))


def _pantry_location(item: ParsedItem) -> str:
    return item.location or default_location(item.category)


async def apply_parsed_actions(
    services: Services,
    household_id: str,
    user_id: int,
    actions: list[ParsedAction],
    now: datetime,
) -> ActionResult:
    """Persist parser actions. Consuming a missing product becomes a note, not an error."""

    result = ActionResult()
    for action in actions:
        if action.type == "add_to_shopping_list":
            for item in action.items:
                result.shopping_added.append(
                    await services.shopping.add_item(
                        household_id,
                        item.name,
                        item.quantity,
                        item.unit,
                        item.category,
                        user_id,
                        now,
                    )
                )
        elif action.type == "add_pantry_item":
            for item in action.items:
                result.pantry_added.append(
                    await services.pantry.add_item(
                        household_id,
                        item.name,
                        item.quantity,
                        item.unit,
                        item.category,
                        _pantry_location(item),
                        item.expires_on,
                        None,
                        now,
                    )
                )
        elif action.type == "consume_item":
            for item in action.items:
                existing = await services.pantry.find_active_by_name(household_id, item.name)
                if existing is None:
                    result.notes.append(f"{item.name} is not in the pantry")
                    continue
                amount = min(item.quantity, existing.quantity)
                result.consumed.append(
                    await services.pantry.consume(existing.id, household_id, amount, now)
                )
        elif action.type == "check_inventory":
            query = (action.query or "").strip()
            location = query.lower() if query.lower() in LOCATIONS else None
            matching = await services.pantry.list_active(household_id, location=location)
            if location is None and query:
                lowered = query.lower()
                matching = [item for item in matching if lowered in item.name.lower()]
            label = query.capitalize() if query else "Pantry"
            if not matching:
                result.notes.append(f"{label}: no matching items")
                continue
            preview = ", ".join(
                f"{format_quantity(item.quantity)} {item.unit} {item.name}"
                for item in matching[:6]
            )
            more = f" and {len(matching) - 6} more" if len(matching) > 6 else ""
            result.notes.append(f"{label}: {len(matching)} item(s) — {preview}{more}")
    return result
