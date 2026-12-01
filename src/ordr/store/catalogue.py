"""Product list for the demo store. Made-up products, prices in whole paise.

A small built-in list, used by the tests. Set CATALOGUE_PATH=catalogue.json for the full store
(built by scripts/build_catalogue.py). File format: a JSON list of products shaped like the
entries below (`variations` hold `sku_id`, `spin_id`, `pack`, `mrp_paise`, `price_paise`,
`max_qty`).
"""

import json
import os
from pathlib import Path
from typing import Any

HAMPER_SKU = "sku_hamper_1"
HAMPER_SPIN = "spin_hamper_1"

# Aisles for the store app, in display order: (key, label, icon). The icon names a <symbol> in
# page.html. Labels are in the search text too, so "spices" or "pickles" still finds the aisle.
CATEGORIES: list[tuple[str, str, str]] = [
    ("vegetables", "Fresh Vegetables", "veg"),
    ("fruits", "Fresh Fruits", "fruit"),
    ("dairy", "Milk, Curd and Paneer", "milk"),
    ("bakery", "Bread and Eggs", "bread"),
    ("staples", "Atta, Rice and Dal", "grain"),
    ("oil-ghee", "Oils and Ghee", "oil"),
    ("masala", "Masalas and Spices", "spice"),
    ("sugar-salt", "Salt, Sugar and Jaggery", "sugar"),
    ("breakfast", "Breakfast and Spreads", "bowl"),
    ("tea-coffee", "Tea and Coffee", "cup"),
    ("snacks", "Chips and Namkeen", "chips"),
    ("biscuits", "Biscuits and Cookies", "biscuit"),
    ("sweets", "Sweets and Chocolates", "sweet"),
    ("instant", "Instant and Frozen", "noodles"),
    ("sauces", "Sauces and Pickles", "jar"),
    ("dry-fruits", "Dry Fruits and Nuts", "nut"),
    ("drinks", "Cold Drinks and Juices", "bottle"),
    ("baby", "Baby Care", "baby"),
    ("personal", "Personal Care", "soap"),
    ("cleaning", "Cleaning Essentials", "spray"),
    ("kitchen", "Home and Kitchen", "home"),
    ("pooja", "Pooja Needs", "lamp"),
    ("pet", "Pet Care", "paw"),
    ("gifting", "Gifting", "gift"),
]
CATEGORY_KEYS = frozenset(key for key, _, _ in CATEGORIES)
CATEGORY_LABELS = {key: label for key, label, _ in CATEGORIES}
# Older category names (the built-in list below) shown under the nearest aisle.
LEGACY_CATEGORIES = {
    "milk": "dairy",
    "eggs": "bakery",
    "oil": "oil-ghee",
    "spices": "masala",
    "beverages": "tea-coffee",
    "household": "cleaning",
    "personal care": "personal",
}


def aisle(product: dict) -> str:
    """The store-app aisle for a product. Unknown categories land in staples."""
    category = product.get("category", "")
    category = LEGACY_CATEGORIES.get(category, category)
    return category if category in CATEGORY_KEYS else "staples"


def _v(sku: str, pack: str, mrp: int, price: int, max_qty: int = 6, veg: bool = True) -> dict:
    return {
        "sku_id": f"sku_{sku}",
        "spin_id": f"spin_{sku}",
        "pack": pack,
        "mrp_paise": mrp * 100,
        "price_paise": price * 100,
        "max_qty": max_qty,
        "veg": veg,
        "in_stock": True,
    }


BUILTIN: list[dict[str, Any]] = [
    {
        "product_id": "p_nandini_toned",
        "name": "Nandini Toned Milk",
        "brand": "Nandini",
        "category": "milk",
        "keywords": ["dairy", "haalu"],
        "variations": [
            _v("nandini_toned_500ml", "500 ml", 28, 27, 10),
            _v("nandini_toned_1l", "1 L", 56, 55, 10),
        ],
    },
    {
        "product_id": "p_greenmeadow_fc",
        "name": "Greenmeadow Full Cream Milk",
        "brand": "Greenmeadow",
        "category": "milk",
        "keywords": ["dairy", "haalu"],
        "variations": [
            _v("greenmeadow_fc_500ml", "500 ml", 36, 34, 10),
            _v("greenmeadow_fc_1l", "1 L", 70, 66, 10),
        ],
    },
    {
        "product_id": "p_nandini_curd",
        "name": "Nandini Good Life Curd",
        "brand": "Nandini",
        "category": "dairy",
        "keywords": ["curd", "yogurt", "mosaru"],
        "variations": [
            _v("nandini_curd_500g", "500 g", 34, 32),
            _v("nandini_curd_1kg", "1 kg", 66, 62),
        ],
    },
    {
        "product_id": "p_atta",
        "name": "Sunrise Whole Wheat Atta",
        "brand": "Sunrise",
        "category": "staples",
        "keywords": ["atta", "wheat flour", "godhi hittu"],
        "variations": [
            _v("sunrise_atta_5kg", "5 kg", 295, 285, 4),
            _v("sunrise_atta_10kg", "10 kg", 570, 549, 2),
        ],
    },
    {
        "product_id": "p_rice",
        "name": "Golden Fields Sona Masoori Rice",
        "brand": "Golden Fields",
        "category": "staples",
        "keywords": ["rice", "akki"],
        "variations": [_v("gf_rice_5kg", "5 kg", 399, 379, 4)],
    },
    {
        "product_id": "p_toor",
        "name": "Everyday Select Toor Dal",
        "brand": "Everyday Select",
        "category": "staples",
        "keywords": ["dal", "tuvar", "togari bele"],
        "variations": [_v("everyday_toor_1kg", "1 kg", 165, 155, 5)],
    },
    {
        "product_id": "p_sugar",
        "name": "Sweetway Sugar",
        "brand": "Sweetway",
        "category": "staples",
        "keywords": ["sugar", "sakkare"],
        "variations": [_v("sweetway_sugar_1kg", "1 kg", 52, 48, 5)],
    },
    {
        "product_id": "p_salt",
        "name": "Saltmark Iodised Salt",
        "brand": "Saltmark",
        "category": "staples",
        "keywords": ["salt", "uppu"],
        "variations": [_v("saltmark_salt_1kg", "1 kg", 28, 25, 5)],
    },
    {
        "product_id": "p_eggs",
        "name": "Farm Fresh Eggs",
        "brand": "Farm Fresh",
        "category": "eggs",
        "keywords": ["egg", "motte"],
        "variations": [
            _v("ff_eggs_6", "6 pcs", 54, 52, 6, veg=False),
            _v("ff_eggs_12", "12 pcs", 104, 99, 4, veg=False),
        ],
    },
    {
        "product_id": "p_onion",
        "name": "Onion",
        "brand": "Fresh",
        "category": "vegetables",
        "keywords": ["onion", "eerulli"],
        "variations": [_v("fresh_onion_1kg", "1 kg", 45, 39, 5)],
    },
    {
        "product_id": "p_tomato",
        "name": "Tomato",
        "brand": "Fresh",
        "category": "vegetables",
        "keywords": ["tomato", "tamatar"],
        "variations": [_v("fresh_tomato_500g", "500 g", 28, 25, 5)],
    },
    {
        "product_id": "p_banana",
        "name": "Robusta Banana",
        "brand": "Fresh",
        "category": "fruits",
        "keywords": ["banana", "bale hannu"],
        "variations": [_v("fresh_banana_6", "6 pcs", 40, 36, 5)],
    },
    {
        "product_id": "p_oil",
        "name": "Brightfield Sunflower Oil",
        "brand": "Brightfield",
        "category": "staples",
        "keywords": ["oil", "cooking oil", "enne"],
        "variations": [
            _v("brightfield_oil_1l", "1 L", 160, 149, 4),
            _v("brightfield_oil_5l", "5 L", 780, 745, 2),
        ],
    },
    {
        "product_id": "p_tea",
        "name": "Hillside Tea Gold",
        "brand": "Hillside",
        "category": "beverages",
        "keywords": ["tea", "chai", "tea powder"],
        "variations": [
            _v("hillside_tea_250g", "250 g", 130, 122, 4),
            _v("hillside_tea_500g", "500 g", 250, 239, 3),
        ],
    },
    {
        "product_id": "p_bread",
        "name": "Daily Fresh Sandwich Bread",
        "brand": "Daily Fresh",
        "category": "bakery",
        "keywords": ["bread"],
        "variations": [_v("dailyfresh_bread_400g", "400 g", 45, 42, 5)],
    },
    {
        "product_id": "p_marie",
        "name": "Crunchy Marie Biscuits",
        "brand": "Crunchy",
        "category": "snacks",
        "keywords": ["biscuit", "marie"],
        "variations": [_v("crunchy_marie_250g", "250 g", 35, 32, 6)],
    },
    {
        "product_id": "p_hamper",
        "name": "Diwali Dry Fruit Gift Hamper",
        "brand": "Royal Harvest",
        "category": "gifting",
        "keywords": ["gift", "hamper", "dry fruits"],
        "variations": [
            {
                "sku_id": HAMPER_SKU,
                "spin_id": HAMPER_SPIN,
                "pack": "1 pc",
                "mrp_paise": 219900,
                "price_paise": 199900,
                "max_qty": 2,
                "veg": True,
                "in_stock": True,
            }
        ],
    },
]


def load_catalogue(path: str | Path | None = None) -> list[dict[str, Any]]:
    """Read a catalogue file, or fall back to the built-in list."""
    chosen = path or os.environ.get("CATALOGUE_PATH")
    if not chosen:
        return json.loads(json.dumps(BUILTIN))  # deep copy, the store edits stock flags
    return json.loads(Path(chosen).read_text(encoding="utf-8"))
