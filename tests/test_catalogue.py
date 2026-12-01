"""Checks on catalogue.json (about 1,000 products): made-up brands only, paise, aisles, Kannada
words, packs, and search that ranks the right products first."""

import re
from pathlib import Path

import pytest

from ordr.store.catalogue import CATEGORY_KEYS, load_catalogue
from ordr.store.state import DemoStore

CATALOGUE_FILE = Path(__file__).parent.parent / "catalogue.json"
# Real Indian grocery and FMCG brands. Matched as whole words, so "kitchen" is not "itc".
REAL_BRANDS = frozenset(
    {
        "nandini", "amul", "aashirvaad", "tata", "britannia", "fortune", "surf", "swiggy",
        "zepto", "instamart", "haldiram", "haldirams", "mtr", "parle", "nestle", "dabur",
        "patanjali", "itc", "colgate", "dettol", "lays", "kurkure", "maggi", "kissan",
        "saffola", "everest", "mdh", "cadbury", "bournvita", "horlicks", "bru", "nescafe",
        "himalaya", "dove", "lifebuoy", "harpic", "lizol", "vim", "pampers", "huggies",
        "pedigree", "whiskas", "kelloggs", "quaker", "maaza", "frooti", "pepsi", "coca",
        "sunfeast", "bingo", "noice", "milky", "heritage", "hatsun", "akshayakalpa", "id",
    }
)  # fmt: skip
MEDICINE = ("tablet", "capsule", "syrup for", "paracetamol", "antibiotic", "ointment")


@pytest.fixture(scope="module")
def items():
    return load_catalogue(CATALOGUE_FILE)


@pytest.fixture
def store(monkeypatch):
    monkeypatch.setenv("CATALOGUE_PATH", str(CATALOGUE_FILE))
    return DemoStore()


def names(store, query):
    return [p["displayName"] for p in store.search_products("addr_home", query)["products"]]


def test_catalogue_json_has_about_1000_items_with_unique_ids_and_paise(items):
    assert len(items) >= 900
    product_ids = [p["product_id"] for p in items]
    assert len(set(product_ids)) == len(product_ids)
    skus, spins = [], []
    for p in items:
        assert p["name"] and p["brand"] and p["category"] and p["keywords"]
        assert p["variations"]
        for v in p["variations"]:
            skus.append(v["sku_id"])
            spins.append(v["spin_id"])
            assert isinstance(v["mrp_paise"], int) and v["mrp_paise"] > 0
            assert isinstance(v["price_paise"], int) and 0 < v["price_paise"] <= v["mrp_paise"]
            assert v["mrp_paise"] % 100 == 0 and v["price_paise"] % 100 == 0
            assert isinstance(v["max_qty"], int) and v["max_qty"] > 0
            assert isinstance(v["veg"], bool) and isinstance(v["in_stock"], bool)
    assert len(set(skus)) == len(skus)
    assert len(set(spins)) == len(spins)


def test_every_product_is_in_a_known_aisle_and_every_aisle_has_items(items):
    used = {p["category"] for p in items}
    assert used <= CATEGORY_KEYS
    assert used == CATEGORY_KEYS


def test_catalogue_json_uses_only_made_up_brands(items):
    for p in items:
        words = set(re.split(r"[^a-z]+", f"{p['brand']} {p['name']}".lower()))
        assert not words & REAL_BRANDS, f"real brand in {p['name']!r}"


def test_no_medicines(items):
    for p in items:
        text = " ".join([p["name"], *p["keywords"]]).lower()
        assert not any(word in text for word in MEDICINE), p["name"]


def test_demo_items_keep_their_ids_and_prices(items):
    """The demo order and the gate tests use these. The generator must never move them."""
    by_sku = {v["sku_id"]: v for p in items for v in p["variations"]}
    assert by_sku["sku_kaveri_toned_1l"]["price_paise"] == 5500
    assert by_sku["sku_sunrise_atta_5kg"]["price_paise"] == 28500
    assert by_sku["sku_hamper_1"]["price_paise"] == 199900


def test_some_items_are_out_of_stock_for_the_demo(items):
    assert any(not v["in_stock"] for p in items for v in p["variations"])


def test_catalogue_json_has_two_packs_for_staples_and_kannada_keywords(store):
    for query in ("milk", "atta", "rice", "oil", "toor dal"):
        products = store.search_products("addr_home", query)["products"]
        assert products, query
        assert any(len(p["variations"]) >= 2 for p in products), query
    for word in ("haalu", "godhi", "mosaru", "eerulli", "akki", "togari", "ಹಾಲು", "ಈರುಳ್ಳಿ"):
        assert store.search_products("addr_home", word)["products"], word


def test_search_matches_word_starts_not_any_substring(store):
    assert all("oil" in n.lower() or "ghee" in n.lower() for n in names(store, "oil")[:6])
    assert names(store, "dal")[0].endswith("Dal")
    # The store now stocks several brands of toor dal (W3 realism): the original still ranks
    # first on ties, and every hit is genuinely a toor dal.
    toor_dal = names(store, "toor dal")
    assert toor_dal[0] == "Everyday Select Toor Dal"
    assert len(toor_dal) > 1 and all("Toor Dal" in n for n in toor_dal)
    assert names(store, "eerulli")[0] == "Red Onion"


def test_search_puts_the_original_demo_items_first_on_ties(store):
    assert names(store, "milk")[:2] == ["Kaveri Toned Milk", "Greenmeadow Full Cream Milk"]


def test_aisle_words_still_find_the_aisle_when_nothing_else_matches(store):
    assert names(store, "spices")


def test_plural_queries_still_find_the_singular_product(store):
    assert "Red Onion" in names(store, "onions")
    assert any("Tomato" in n for n in names(store, "tomatoes"))
    assert any("Egg" in n for n in names(store, "eggs"))


def test_basic_stationery_is_stocked(store):
    for word in ("pen", "pencil", "notebook", "eraser", "stapler"):
        assert names(store, word), word


def test_not_in_this_store_offers_close_real_items_not_a_silent_swap(store):
    data = store.search_products("addr_home", "nilgiri soap xyz")
    assert data["products"] == []
    assert data.get("similarProducts"), "a near-miss should still offer something close"
    for p in data["similarProducts"]:
        assert "soap" in p["displayName"].lower() or "soap" in str(p).lower()


def test_a_truly_unstocked_item_offers_nothing_to_tap(store):
    data = store.search_products("addr_home", "paracetamol tablet")
    assert data["products"] == []
    assert not data.get("similarProducts")


def test_sponsored_products_are_valid_and_rank_first(items, store):
    sponsored = [p for p in items if p.get("sponsored")]
    assert sponsored
    for p in items:
        if "sponsored" in p:
            assert isinstance(p["sponsored"], bool)
    for query in ("ice cream", "biscuits"):
        products = store.search_products("addr_home", query)["products"]
        assert products
        assert products[0]["sponsored"] is True
