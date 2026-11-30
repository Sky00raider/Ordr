"""Checks on Joel's 40-item catalogue.json: made-up brands only, paise, Kannada words, packs."""

from pathlib import Path

from ordr.store.catalogue import load_catalogue
from ordr.store.state import DemoStore

CATALOGUE_FILE = Path(__file__).parent.parent / "catalogue.json"
REAL_BRANDS = frozenset(
    {"nandini", "amul", "aashirvaad", "tata", "britannia", "fortune", "surf", "swiggy", "zepto"}
)


def test_catalogue_json_has_about_40_items_with_unique_ids_and_paise():
    items = load_catalogue(CATALOGUE_FILE)
    assert len(items) >= 40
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
            assert isinstance(v["max_qty"], int) and v["max_qty"] > 0
    assert len(set(skus)) == len(skus)
    assert len(set(spins)) == len(spins)


def test_catalogue_json_uses_only_made_up_brands():
    items = load_catalogue(CATALOGUE_FILE)
    for p in items:
        text = f"{p['brand']} {p['name']}".lower()
        for banned in REAL_BRANDS:
            assert banned not in text, f"real brand {banned!r} found in {p['name']!r}"


def test_catalogue_json_has_two_packs_for_staples_and_kannada_keywords(monkeypatch):
    monkeypatch.setenv("CATALOGUE_PATH", str(CATALOGUE_FILE))
    store = DemoStore()
    for query in ("milk", "atta", "rice", "oil", "toor dal"):
        products = store.search_products("addr_home", query)["products"]
        assert products, query
        assert any(len(p["variations"]) >= 2 for p in products), query
    assert store.search_products("addr_home", "haalu")["products"]
    assert store.search_products("addr_home", "godhi")["products"]
    assert store.search_products("addr_home", "mosaru")["products"]
