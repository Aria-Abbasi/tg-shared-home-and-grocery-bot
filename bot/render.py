"""HTML-safe text rendering for every bot surface.

Every user-supplied string passes through html.escape before it is interpolated.
"""

from __future__ import annotations

import html
from datetime import date

from db.models import (
    Household,
    HouseholdMember,
    InventorySummary,
    PantryItem,
    ShoppingItem,
    format_quantity,
)
from nlp.pantry_parser import ParsedAction
from nlp.taxonomy import category_label
from time_utils import human_day

CHECKLIST_PAGE_SIZE = 6
PANTRY_PAGE_SIZE = 6


def esc(value: object) -> str:
    return html.escape(str(value))


def clip(value: str, limit: int = 48) -> str:
    cleaned = " ".join(value.split())
    if len(cleaned) <= limit:
        return cleaned
    return cleaned[: limit - 1].rstrip() + "…"


def quantity_text(quantity: float, unit: str) -> str:
    amount = format_quantity(quantity)
    if unit == "pcs":
        if abs(quantity - 1.0) < 1e-9:
            return ""
        return f"{amount} × "
    return f"{amount} {unit} "


def paginate(items: list, page: int, per_page: int) -> tuple[list, int, int]:
    total_pages = max(1, (len(items) + per_page - 1) // per_page)
    effective = max(0, min(page, total_pages - 1))
    start = effective * per_page
    return items[start : start + per_page], effective, total_pages


def checklist_text(
    household: Household,
    items: list[ShoppingItem],
    page: int,
) -> tuple[str, list[ShoppingItem], int, int]:
    """Return text, the page slice, current page, and total pages."""

    page_items, current, pages = paginate(items, page, CHECKLIST_PAGE_SIZE)
    open_count = sum(1 for item in items if item.status == "open")
    bought_count = sum(1 for item in items if item.status == "bought")
    lines = [
        "🛒 <b>Shared shopping list</b>",
        f"<i>{esc(household.title)} · {open_count} to buy · {bought_count} checked</i>",
    ]
    if not items:
        lines.extend(["", "The list is empty.", "Send /add milk or tell me what ran out."])
        return "\n".join(lines), page_items, current, pages
    lines.append("")
    last_category: str | None = None
    for item in page_items:
        if item.category != last_category:
            lines.append(f"<b>{esc(category_label(item.category))}</b>")
            last_category = item.category
        mark = "✅" if item.status == "bought" else "☐"
        lines.append(f"{mark} {esc(quantity_text(item.quantity, item.unit))}{esc(item.name)}")
    if pages > 1:
        lines.extend(["", f"<i>Page {current + 1} of {pages}</i>"])
    return "\n".join(lines), page_items, current, pages


def pantry_text(
    household: Household,
    items: list[PantryItem],
    page: int,
    summary: InventorySummary,
    today: date,
    window_days: int,
) -> tuple[str, list[PantryItem], int, int]:
    page_items, current, pages = paginate(items, page, PANTRY_PAGE_SIZE)
    lines = [
        "🧺 <b>Pantry inventory</b>",
        (
            f"<i>{esc(household.title)} · {summary.total_items} active · "
            f"{summary.expiring_items} expiring within {window_days} days</i>"
        ),
    ]
    if not items:
        lines.extend(["", "Nothing in the pantry yet.", "Use /add to record a purchase."])
        return "\n".join(lines), page_items, current, pages
    lines.append("")
    last_location: str | None = None
    for item in page_items:
        if item.location != last_location:
            lines.append(f"<b>{esc(item.location.capitalize())}</b>")
            last_location = item.location
        expiry = ""
        if item.expires_on is not None:
            expiry = f" — best by {esc(human_day(item.expires_on, today))}"
        lines.append(
            f"• {esc(quantity_text(item.quantity, item.unit))}{esc(item.name)}{expiry}"
        )
    if pages > 1:
        lines.extend(["", f"<i>Page {current + 1} of {pages}</i>"])
    return "\n".join(lines), page_items, current, pages


def expiry_card_text(item: PantryItem, today: date, *, resolved: str | None = None) -> str:
    header = f"⏳ <b>{esc(item.name)}</b>"
    details = (
        f"{esc(quantity_text(item.quantity, item.unit))}{esc(item.category)}"
        f" · {esc(item.location)}"
    )
    if item.expires_on is not None:
        details += (
            f" · expires {esc(human_day(item.expires_on, today))}"
            f" ({item.expires_on.isoformat()})"
        )
    if resolved is not None:
        return f"{header}\n{details}\n\n{resolved}"
    return f"{header}\n{details}"


def pending_text(proposal_actions: list[ParsedAction], source: str, household_title: str) -> str:
    source_label = "matched local rules" if source == "fallback" else "parsed by the language model"
    lines = [
        "👀 <b>Review before applying</b>",
        f"<i>{esc(household_title)} · {source_label}</i>",
        "",
    ]
    shown = 0
    for action in proposal_actions:
        if action.type == "check_inventory":
            query = f" for {esc(action.query)}" if action.query else ""
            lines.append(f"<b>Inventory check</b>{query}")
            continue
        title = {
            "add_to_shopping_list": "Add to shopping list",
            "add_pantry_item": "Add to pantry",
            "consume_item": "Consume from pantry",
        }.get(action.type, action.type)
        lines.append(f"<b>{esc(title)}</b>")
        for item in action.items:
            if shown >= 14:
                continue
            detail = f"• {esc(quantity_text(item.quantity, item.unit))}{esc(item.name)}"
            if item.location:
                detail += f" ({esc(item.location)})"
            if item.expires_on:
                detail += f", expires {item.expires_on.isoformat()}"
            lines.append(detail)
            shown += 1
    remaining = sum(len(action.items) for action in proposal_actions) - shown
    if remaining > 0:
        lines.append(f"<i>and {remaining} more item(s)</i>")
    return "\n".join(lines)


def action_result_text(result, household_title: str) -> str:
    shopping, pantry, consumed = result.totals
    lines = [
        "✅ <b>Applied</b>",
        f"<i>{esc(household_title)}</i>",
        f"Added to shopping list: {shopping}",
        f"Added to pantry: {pantry}",
        f"Consumed: {consumed}",
    ]
    for note in result.notes[:6]:
        lines.append(f"• {esc(note)}")
    return "\n".join(lines)


def moved_summary_text(moved: list, household_title: str) -> str:
    lines = [
        "📦 <b>Moved to the pantry</b>",
        f"<i>{esc(household_title)} · {len(moved)} item(s)</i>",
        "",
    ]
    for result in moved[:15]:
        item = result.pantry_item
        lines.append(
            f"• {esc(quantity_text(item.quantity, item.unit))}{esc(item.name)} "
            f"→ {esc(item.location)}"
        )
    if len(moved) > 15:
        lines.append(f"<i>and {len(moved) - 15} more</i>")
    return "\n".join(lines)


def household_text(household: Household, members: list[HouseholdMember]) -> str:
    lines = [
        f"🏠 <b>{esc(household.title)}</b>",
        f"Created {household.created_at.date().isoformat()}",
        f"Members: {len(members)}",
        "",
    ]
    for member in members:
        lines.append(
            f"• <code>{member.user_id}</code> — {esc(member.role)}, "
            f"joined {member.joined_at.date().isoformat()}"
        )
    lines.extend(
        [
            "",
            "Everyone on the allowlist shares this household.",
            "Send /start in a group so the checklist follows that chat.",
        ]
    )
    return "\n".join(lines)


def stats_text(
    household: Household,
    members: int,
    shopping_open: int,
    shopping_bought: int,
    summary: InventorySummary,
) -> str:
    locations = ", ".join(
        f"{name}: {count}" for name, count in sorted(summary.by_location.items())
    ) or "none"
    lines = [
        "📊 <b>Household stats</b>",
        f"<i>{esc(household.title)}</i>",
        "",
        f"Shopping list: {shopping_open} open, {shopping_bought} checked",
        f"Pantry: {summary.total_items} active ({esc(locations)})",
        f"Expiring soon: {summary.expiring_items}",
        f"Consumed all time: {summary.consumed_items}",
        f"Members: {members}",
    ]
    if summary.by_category:
        categories = ", ".join(
            f"{name}: {count}"
            for name, count in sorted(
                summary.by_category.items(), key=lambda pair: (-pair[1], pair[0])
            )
        )
        lines.append(f"By aisle: {esc(categories)}")
    return "\n".join(lines)


def help_text() -> str:
    return (
        "🧺 <b>How this pantry bot works</b>\n\n"
        "<b>Commands</b>\n"
        "/list — live shared shopping checklist\n"
        "/add &lt;text&gt; — parse a sentence into actions\n"
        "/add — enter an item manually, step by step\n"
        "/shop — open the shopping checklist\n"
        "/pantry — inventory by location\n"
        "/expiring — items close to their date\n"
        "/scan — add a product from a barcode photo\n"
        "/household — members and household details\n"
        "/stats — counts for list and stock\n"
        "/cancel — leave the current step\n\n"
        "<b>Natural language</b>\n"
        "Send /add followed by a sentence:\n"
        "/add milk and eggs ran out\n"
        "/add put 2 chicken in the freezer expiring Friday\n"
        "/add used 2 eggs\n"
        "/add what is in the freezer?\n\n"
        "Previews are never applied until you press Apply."
    )


def start_text(household: Household, member_count: int) -> str:
    return (
        f"🏠 <b>{esc(household.title)}</b>\n"
        f"{member_count} member(s) share this pantry.\n\n"
        "Keep one shopping list, track what is already at home, and get an "
        "expiry reminder each morning.\n\n"
        "Open the checklist with /list, or send /add milk to start."
    )
