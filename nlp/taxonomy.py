"""Fixed unit and aisle taxonomy shared by the parser, stores, and renderers."""

from __future__ import annotations

import re

CATEGORIES: tuple[str, ...] = (
    "produce",
    "dairy",
    "meat",
    "bakery",
    "frozen",
    "pantry",
    "household",
    "drinks",
    "other",
)

CATEGORY_ORDER: dict[str, int] = {category: index for index, category in enumerate(CATEGORIES)}

CATEGORY_TITLES: dict[str, str] = {
    "produce": "Produce",
    "dairy": "Dairy and eggs",
    "meat": "Meat and fish",
    "bakery": "Bakery",
    "frozen": "Frozen",
    "pantry": "Pantry staples",
    "household": "Household",
    "drinks": "Drinks",
    "other": "Other",
}

UNITS: tuple[str, ...] = ("pcs", "g", "kg", "ml", "l", "pack", "bunch")

UNIT_ALIASES: dict[str, str] = {
    "piece": "pcs",
    "pieces": "pcs",
    "pc": "pcs",
    "pcs": "pcs",
    "unit": "pcs",
    "units": "pcs",
    "bottle": "pcs",
    "bottles": "pcs",
    "can": "pcs",
    "cans": "pcs",
    "tin": "pcs",
    "tins": "pcs",
    "gram": "g",
    "grams": "g",
    "gr": "g",
    "kilogram": "kg",
    "kilograms": "kg",
    "kilo": "kg",
    "kilos": "kg",
    "kg": "kg",
    "millilitre": "ml",
    "millilitres": "ml",
    "milliliter": "ml",
    "milliliters": "ml",
    "ml": "ml",
    "litre": "l",
    "litres": "l",
    "liter": "l",
    "liters": "l",
    "lt": "l",
    "l": "l",
    "packet": "pack",
    "packets": "pack",
    "pack": "pack",
    "packs": "pack",
    "box": "pack",
    "boxes": "pack",
    "bag": "pack",
    "bags": "pack",
    "bunch": "bunch",
    "bunches": "bunch",
    "loaf": "pcs",
    "loaves": "pcs",
}

LOCATIONS: tuple[str, ...] = ("fridge", "freezer", "pantry")

CATEGORY_KEYWORDS: dict[str, tuple[str, ...]] = {
    "produce": (
        "apple",
        "apples",
        "avocado",
        "banana",
        "bananas",
        "berries",
        "broccoli",
        "cabbage",
        "carrot",
        "carrots",
        "celery",
        "cilantro",
        "cucumber",
        "fruit",
        "garlic",
        "ginger",
        "grapes",
        "herbs",
        "lemon",
        "lemons",
        "lettuce",
        "lime",
        "mango",
        "mushroom",
        "mushrooms",
        "onion",
        "onions",
        "orange",
        "oranges",
        "parsley",
        "pear",
        "pepper",
        "peppers",
        "potato",
        "potatoes",
        "salad",
        "spinach",
        "strawberry",
        "tomato",
        "tomatoes",
        "vegetable",
        "vegetables",
        "zucchini",
    ),
    "dairy": (
        "butter",
        "cheese",
        "cream",
        "egg",
        "eggs",
        "kefir",
        "milk",
        "milk powder",
        "mozzarella",
        "parmesan",
        "sour cream",
        "yogurt",
        "yoghurt",
    ),
    "meat": (
        "bacon",
        "beef",
        "chicken",
        "ham",
        "lamb",
        "meat",
        "mince",
        "pork",
        "salmon",
        "sausage",
        "sausages",
        "shrimp",
        "steak",
        "turkey",
        "tuna",
    ),
    "bakery": (
        "bagel",
        "bagels",
        "bread",
        "bun",
        "buns",
        "cake",
        "croissant",
        "loaf",
        "muffin",
        "pastry",
        "pita",
        "roll",
        "rolls",
        "tortilla",
    ),
    "frozen": (
        "frozen",
        "ice cream",
        "frozen berries",
        "frozen peas",
        "frozen pizza",
        "fish fingers",
    ),
    "pantry": (
        "beans",
        "canned",
        "cereal",
        "chocolate",
        "coffee",
        "flour",
        "honey",
        "lentils",
        "noodles",
        "oatmeal",
        "oats",
        "oil",
        "olive oil",
        "pasta",
        "peanut butter",
        "rice",
        "salt",
        "sauce",
        "spice",
        "spices",
        "sugar",
        "tea",
        "tinned",
        "vinegar",
    ),
    "household": (
        "bleach",
        "cleaner",
        "detergent",
        "dish soap",
        "foil",
        "paper towels",
        "shampoo",
        "soap",
        "sponge",
        "tissue",
        "toilet paper",
        "toothpaste",
        "trash bags",
        "washing powder",
    ),
    "drinks": (
        "beer",
        "coffee beans",
        "cola",
        "juice",
        "lemonade",
        "soda",
        "sparkling water",
        "tea bags",
        "water",
        "wine",
    ),
}

_EXPLICIT_CATEGORY_MARKERS: tuple[tuple[re.Pattern[str], str], ...] = (
    (re.compile(r"\bfrozen\b", re.IGNORECASE), "frozen"),
    (re.compile(r"\b(?:canned|tinned)\b", re.IGNORECASE), "pantry"),
)

_KEYWORD_MATCHERS: tuple[tuple[re.Pattern[str], str, int], ...] = tuple(
    (re.compile(r"\b" + re.escape(keyword) + r"\b", re.IGNORECASE), category, len(keyword))
    for category, keywords in CATEGORY_KEYWORDS.items()
    for keyword in keywords
)

_UNIT_LOOKUP = {alias: unit for alias, unit in UNIT_ALIASES.items()}


def normalize_unit(value: str | None, default: str = "pcs") -> str:
    """Map a free-form unit onto the fixed unit list."""

    if value is None:
        return default
    cleaned = value.strip().lower().rstrip(".")
    if not cleaned:
        return default
    return _UNIT_LOOKUP.get(cleaned, default)


def infer_category(text: str) -> str:
    """Infer a supermarket aisle from a product name."""

    if not text or not text.strip():
        return "other"
    for pattern, category in _EXPLICIT_CATEGORY_MARKERS:
        if pattern.search(text):
            return category
    best_category = "other"
    best_length = 0
    for pattern, category, length in _KEYWORD_MATCHERS:
        if length > best_length and pattern.search(text):
            best_category = category
            best_length = length
    return best_category


def normalize_category(value: str | None, name: str = "") -> str:
    cleaned = (value or "").strip().lower()
    if cleaned in CATEGORY_ORDER:
        return cleaned
    return infer_category(name or cleaned)


def default_location(category: str) -> str:
    if category == "frozen":
        return "freezer"
    if category in {"produce", "dairy", "meat", "bakery"}:
        return "fridge"
    return "pantry"


def category_label(category: str) -> str:
    return CATEGORY_TITLES.get(category, CATEGORY_TITLES["other"])


def unit_label(unit: str, quantity: float = 1.0) -> str:
    normalized = normalize_unit(unit)
    if normalized == "pcs" and abs(quantity - 1.0) < 1e-9:
        return "pcs"
    return normalized
