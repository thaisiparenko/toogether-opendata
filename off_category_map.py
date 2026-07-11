#!/usr/bin/env python3
"""
off_category_map.py — OFF `categories_tags` -> one of the 17 `ItemCategory` cases.

This is the OFF analog of USDA's `usda_category_map.csv`. USDA ships a FINITE set
of ~250 category names, so that mapping is a data table. OFF's `categories_tags` is
an OPEN, crowd-sourced taxonomy (tens of thousands of tags), so a table is impractical
— instead this is a faithful PORT of the app's runtime resolver
`BarcodeService.mapCategories(tags:)` (ShoppingList/Services/BarcodeService.swift).

Baking the category at build time with the SAME algorithm the online path uses keeps
the local OFF-core layer consistent with what an online OFF lookup would have produced,
and enforces the project's iron rule (CLAUDE.md #2): oil/fat -> grocery.

Parity is GATED: `selftest()` asserts every case the Swift tests assert
(BarcodeServiceTests: testCategoryTagMapping / testOilTagMapsToGrocery /
testVegetableOilsTagMapsToGrocery / testCondimentAndPantryTagsMapToGrocery). If the
Swift table ever changes, re-sync THIS table and keep the tests passing in BOTH.

IMPORTANT porting invariants (verified against the Swift source):
  * OUTER loop over the keyword table (list order = priority), INNER over tags.
  * The oil/fat pre-pass runs BEFORE the keyword loop and is evaluated PER-TAG.
  * A tag is split on the character class [-_: ] (any one of hyphen/underscore/colon/space).
  * Match = component == keyword  OR  (len(keyword) > 3 AND component.startswith(keyword)).
"""
import re

# The 17 valid ItemCategory rawValues (must match enum ItemCategory in Item.swift).
ITEM_CATEGORIES = {
    "grocery", "dairy", "meat", "fish", "vegetables", "drinks", "bakery",
    "household", "hygiene", "pharmacy", "alcohol", "pets", "frozen", "baby",
    "snacks", "home", "other",
}

# Ordered keyword table — a VERBATIM transcription of `tagCategoryMapping` in
# BarcodeService.mapCategories(tags:). Order is load-bearing (priority = list order).
CATEGORY_RULES = [
    ("alcohol", "alcohol"), ("wine", "alcohol"), ("beer", "alcohol"), ("whisky", "alcohol"), ("vodka", "alcohol"),
    ("tomato", "vegetables"), ("cucumber", "vegetables"), ("carrot", "vegetables"), ("onion", "vegetables"),
    ("garlic", "vegetables"), ("pepper", "vegetables"), ("potato", "vegetables"), ("cabbage", "vegetables"),
    ("fruit", "vegetables"), ("vegetable", "vegetables"), ("berry", "vegetables"), ("apple", "vegetables"),
    ("banana", "vegetables"),
    ("margarine", "dairy"), ("spread", "dairy"), ("butter", "dairy"), ("milk", "dairy"), ("dairy", "dairy"),
    ("dairies", "dairy"), ("cheese", "dairy"), ("yogurt", "dairy"), ("kefir", "dairy"),
    ("oil", "grocery"), ("sauce", "grocery"), ("sauces", "grocery"), ("ketchup", "grocery"), ("mustard", "grocery"),
    ("mayonnaise", "grocery"), ("mayonnaises", "grocery"), ("condiment", "grocery"), ("condiments", "grocery"),
    ("dressing", "grocery"), ("dressings", "grocery"), ("vinegar", "grocery"), ("marinade", "grocery"),
    ("jam", "grocery"), ("jams", "grocery"), ("honey", "grocery"), ("syrup", "grocery"), ("cereal", "grocery"),
    ("cereals", "grocery"), ("oats", "grocery"), ("rice", "grocery"), ("pasta", "grocery"), ("pastas", "grocery"),
    ("noodle", "grocery"), ("noodles", "grocery"), ("flour", "grocery"), ("sugar", "grocery"), ("salt", "grocery"),
    ("spice", "grocery"), ("spices", "grocery"), ("seasoning", "grocery"), ("soup", "grocery"), ("soups", "grocery"),
    ("broth", "grocery"), ("canned", "grocery"), ("pickle", "grocery"), ("pickles", "grocery"), ("groats", "grocery"),
    ("cornflakes", "grocery"),
    ("beverage", "drinks"), ("drink", "drinks"), ("water", "drinks"), ("soda", "drinks"), ("juice", "drinks"),
    ("tea", "drinks"), ("coffee", "drinks"),
    ("meat", "meat"), ("beef", "meat"), ("chicken", "meat"), ("poultry", "meat"), ("pork", "meat"),
    ("sausage", "meat"), ("ham", "meat"),
    ("fish", "fish"), ("seafood", "fish"), ("salmon", "fish"), ("shrimp", "fish"), ("tuna", "fish"),
    ("bread", "bakery"), ("bakery", "bakery"), ("croissant", "bakery"), ("pastry", "bakery"),
    ("pet", "pets"), ("dog", "pets"), ("cat", "pets"), ("animal", "pets"),
    ("soap", "hygiene"), ("shampoo", "hygiene"), ("hygiene", "hygiene"), ("toothpaste", "hygiene"),
    ("pharmacy", "pharmacy"), ("medicine", "pharmacy"), ("pill", "pharmacy"), ("vitamin", "pharmacy"),
    ("detergent", "household"), ("cleaner", "household"), ("household", "household"),
    # Новые категории (Фаза 3.22)
    ("frozen", "frozen"), ("ice-cream", "frozen"), ("pizza", "frozen"), ("dumpling", "frozen"), ("nugget", "frozen"),
    ("baby", "baby"), ("infant", "baby"), ("diaper", "baby"), ("baby-food", "baby"), ("puree", "baby"),
    ("snack", "snacks"), ("cookie", "snacks"), ("chocolate", "snacks"), ("candy", "snacks"), ("sweet", "snacks"),
    ("chips", "snacks"), ("crisps", "snacks"), ("nuts", "snacks"), ("biscuit", "snacks"), ("popcorn", "snacks"),
    ("battery", "home"), ("home", "home"), ("foil", "home"), ("bulb", "home"),
]

_SPLIT = re.compile(r"[-_: ]")


def _components(tag):
    """Lowercase a tag and split on the [-_: ] character class (mirrors Swift)."""
    return _SPLIT.split(tag.lower())


def map_categories(tags):
    """Faithful port of BarcodeService.mapCategories(tags:). Returns an ItemCategory
    rawValue string, or None (unmapped). `tags` is a list like ['en:dairies','en:milks']."""
    # Priority pre-pass (iron rule oil/fat -> grocery), evaluated PER-TAG.
    for tag in tags:
        comps = _components(tag)
        if "oil" in comps or "oils" in comps:
            return "grocery"
        has_fat = ("fat" in comps) or ("fats" in comps)
        has_plant = any(c in ("vegetable", "vegetables", "plant") for c in comps)
        if has_fat and has_plant:
            return "grocery"

    # Keyword table: OUTER over keywords (priority), INNER over tags.
    for keyword, category in CATEGORY_RULES:
        for tag in tags:
            for c in _components(tag):
                if c == keyword or (len(keyword) > 3 and c.startswith(keyword)):
                    return category
    return None


def split_tags(csv_field):
    """OFF CSV stores categories_tags as a comma-joined string; the runtime sees an
    array. Split on comma and drop empties to recover the runtime's [String]."""
    if not csv_field:
        return []
    return [t for t in (s.strip() for s in csv_field.split(",")) if t]


def selftest():
    """Assert parity with the Swift BarcodeServiceTests category assertions. Raises on
    any mismatch so the build ABORTS rather than baking a divergent mapping."""
    cases = [
        (["en:milks", "en:dairies"], "dairy"),
        (["en:carbonated-drinks", "en:beverages"], "drinks"),
        (["en:poultry", "en:chicken-meats"], "meat"),
        (["en:alcoholic-beverages", "en:wines"], "alcohol"),
        (["en:some-weird-unknown-category-tag"], None),
        (["en:beverages", "en:alcoholic-beverages", "en:whiskies"], "alcohol"),
        (["en:plant-based-foods-and-beverages", "en:plant-based-spreads", "en:margarines"], "dairy"),
        (["en:plant-based-foods-and-beverages", "en:tomatoes-in-juice", "en:tomatoes"], "vegetables"),
        (["en:frozen-pizzas", "en:pizzas"], "frozen"),
        (["en:baby-food", "en:puree"], "baby"),
        (["en:chocolate-cookies", "en:snacks"], "snacks"),
        (["en:batteries", "en:home-improvement"], "home"),
        # oil iron rule
        (["en:sunflower-oil"], "grocery"),
        (["en:vegetable-oils"], "grocery"),
        (["en:vegetable-fats"], "grocery"),
        # condiments / pantry -> grocery
        (["en:condiments", "en:mayonnaises"], "grocery"),
        (["en:mustards"], "grocery"),
        (["en:sauces"], "grocery"),
        (["en:ketchup"], "grocery"),
        (["en:jams"], "grocery"),
        (["en:cereals"], "grocery"),
        (["en:vinegars"], "grocery"),
        (["en:milks"], "dairy"),
    ]
    failures = []
    for tags, expected in cases:
        got = map_categories(tags)
        if got != expected:
            failures.append(f"  {tags} -> expected {expected!r}, got {got!r}")
    # every produced value must be a valid ItemCategory rawValue (or None)
    for _, cat in CATEGORY_RULES:
        if cat not in ITEM_CATEGORIES:
            failures.append(f"  keyword table maps to unknown category {cat!r}")
    if failures:
        raise AssertionError("off_category_map selftest FAILED:\n" + "\n".join(failures))
    return len(cases)


if __name__ == "__main__":
    n = selftest()
    print(f"[selftest] OK — {n} parity cases pass, keyword table -> valid ItemCategory rawValues")
