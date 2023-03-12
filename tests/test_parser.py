"""Parser behaviour: LLM validation, fallbacks, normalisation, and bounds."""

from __future__ import annotations

import json
from datetime import date

import httpx

from nlp.pantry_parser import PantryParser
from tests.conftest import completion, json_completion

TODAY = date(2025, 3, 10)


def test_llm_parses_multi_item_shopping_and_normalises_units(make_llm) -> None:
    fence = chr(96) * 3
    payload = {
        "actions": [
            {
                "type": "add_to_shopping_list",
                "items": [
                    {"name": "milk", "quantity": 2, "unit": "litre", "category": "dairy"},
                    {"name": "eggs", "quantity": 12, "unit": "pieces", "category": "dairy"},
                    {"name": "bread", "quantity": 1, "unit": "loaf", "category": "bakery"},
                ],
            },
            {"type": "consume_item", "items": [{"name": "eggs", "quantity": 2}]},
            {"type": "check_inventory", "items": [], "query": "freezer"},
            {"type": "remove_everything", "items": [{"name": "sofa", "quantity": 1}]},
        ]
    }
    seen: list[dict] = []

    def handler(request: httpx.Request) -> httpx.Response:
        assert str(request.url) == "https://llm.example.test/v1/chat/completions"
        body = json.loads(request.content)
        seen.append(body)
        content = fence + "json\n" + json.dumps(payload) + "\n" + fence
        return completion(content)

    async def scenario() -> None:
        parser = PantryParser(make_llm(handler))
        parsed = await parser.parse("milk and eggs for the shopping list", TODAY, "hh-1")
        assert parsed.source == "llm"
        assert [action.type for action in parsed.actions] == [
            "add_to_shopping_list",
            "consume_item",
            "check_inventory",
        ]
        shopping = parsed.actions[0].items
        assert [item.name for item in shopping] == ["milk", "eggs", "bread"]
        assert shopping[0].quantity == 2
        assert shopping[0].unit == "l"
        assert shopping[1].unit == "pcs"
        assert shopping[2].category == "bakery"
        assert parsed.actions[2].query == "freezer"

    import asyncio

    asyncio.run(scenario())
    assert seen[0]["model"] == "test-model"
    assert seen[0]["response_format"] == {"type": "json_object"}


def test_llm_parses_freezer_expiry_and_drops_invalid_items(make_llm) -> None:
    payload = {
        "actions": [
            {
                "type": "add_pantry_item",
                "items": [
                    {
                        "name": "chicken",
                        "quantity": 1,
                        "unit": "kg",
                        "category": "meat",
                        "location": "freezer",
                        "expires_on": "Friday",
                    },
                    {"name": "broken", "quantity": 0, "unit": "kg"},
                    {"name": "", "quantity": 2},
                ],
            }
        ]
    }

    def handler(request: httpx.Request) -> httpx.Response:
        return json_completion(payload)

    async def scenario() -> None:
        parser = PantryParser(make_llm(handler))
        parsed = await parser.parse("put chicken away", TODAY, "hh-1")
        items = parsed.actions[0].items
        assert len(items) == 1
        assert items[0].name == "chicken"
        assert items[0].location == "freezer"
        assert items[0].expires_on == date(2025, 3, 14)

    import asyncio

    asyncio.run(scenario())


def test_invalid_json_and_timeout_fall_back_to_rules(make_llm) -> None:
    def invalid_handler(request: httpx.Request) -> httpx.Response:
        return completion("this is not json")

    timeout_calls: list[int] = []

    def timeout_handler(request: httpx.Request) -> httpx.Response:
        timeout_calls.append(1)
        raise httpx.TimeoutException("timed out")

    async def scenario() -> None:
        parser = PantryParser(make_llm(invalid_handler))
        parsed = await parser.parse("milk and eggs ran out", TODAY, "hh-1")
        assert parsed.source == "fallback"
        assert parsed.actions[0].type == "add_to_shopping_list"
        assert [item.name for item in parsed.actions[0].items] == ["milk", "eggs"]

        slow_parser = PantryParser(make_llm(timeout_handler))
        fallback = await slow_parser.parse(
            "put 2 chicken in the freezer expiring Friday", TODAY, "hh-1"
        )
        assert fallback.source == "fallback"
        assert fallback.actions[0].type == "add_pantry_item"
        chicken = fallback.actions[0].items[0]
        assert chicken.name == "chicken"
        assert chicken.quantity == 2
        assert chicken.location == "freezer"
        assert chicken.expires_on == date(2025, 3, 14)

    import asyncio

    asyncio.run(scenario())
    assert len(timeout_calls) == 3


def test_rule_fallback_handles_consume_inventory_bought_and_caps_items() -> None:
    async def scenario() -> None:
        parser = PantryParser(None)
        consumed = await parser.parse("used 2 eggs", TODAY, "hh-1")
        assert consumed.source == "fallback"
        assert consumed.actions[0].type == "consume_item"
        assert consumed.actions[0].items[0].name == "eggs"
        assert consumed.actions[0].items[0].quantity == 2

        inventory = await parser.parse("what's in the freezer?", TODAY, "hh-1")
        assert inventory.actions[0].type == "check_inventory"
        assert inventory.actions[0].query == "freezer"

        bought = await parser.parse("bought 2 milk", TODAY, "hh-1")
        assert bought.actions[0].type == "add_pantry_item"
        assert bought.actions[0].items[0].name == "milk"

        long_text = "we need " + ", ".join(f"item{index}" for index in range(30))
        capped = await parser.parse(long_text, TODAY, "hh-1")
        assert len(capped.actions[0].items) == 25
        assert capped.source == "fallback"

        huge_date = await parser.parse(
            "put milk in the freezer expiring in 999999999999 days", TODAY, "hh-1"
        )
        assert huge_date.actions[0].type == "add_pantry_item"
        assert huge_date.actions[0].items[0].expires_on is None

        empty = await parser.parse("hello there", TODAY, "hh-1")
        assert empty.actions == []

    import asyncio

    asyncio.run(scenario())
