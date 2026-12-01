# ruff: noqa: E501  (the product table keeps one product per line)
"""Build catalogue.json for the demo store: about 300 made-up products.

Run from the repo root: python scripts/build_catalogue.py

The 42 original products keep their ids, packs and prices (the demo order and the tests use
them); only their aisle is updated. Everything else is generated from the table below, the same
way every run, so the file only changes when this table does.

Row format, one product per line:
    slug | Name | Brand | keywords, comma separated | pack:price; pack:price | flags
Prices are offer prices in whole rupees. MRP is derived from a fixed discount per pack.
Flags: nv (non-veg), oos (all packs out of stock), oosN (pack N out of stock, 1-based),
maxN (max quantity per pack), sponsored (ranked first in search).
Made-up brands only. Groceries and essentials only: no medicines.
"""

import hashlib
import json
import math
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))

from ordr.store.catalogue import CATEGORY_KEYS  # noqa: E402

OUT = ROOT / "catalogue.json"

# The original 42 products and their new aisle.
ORIGINAL_AISLE = {
    "p_kaveri_toned": "dairy",
    "p_greenmeadow_fc": "dairy",
    "p_kaveri_curd": "dairy",
    "p_malnad_butter": "dairy",
    "p_malnad_ghee": "oil-ghee",
    "p_kaveri_paneer": "dairy",
    "p_sunrise_atta": "staples",
    "p_golden_rice": "staples",
    "p_golden_ragi": "staples",
    "p_sunrise_rava": "staples",
    "p_everyday_toor": "staples",
    "p_everyday_moong": "staples",
    "p_everyday_chana": "staples",
    "p_everyday_urad": "staples",
    "p_brightfield_sunflower": "oil-ghee",
    "p_brightfield_groundnut": "oil-ghee",
    "p_sweetway_sugar": "sugar-salt",
    "p_sweetway_jaggery": "sugar-salt",
    "p_saltmark_salt": "sugar-salt",
    "p_spicecraft_turmeric": "masala",
    "p_spicecraft_chilli": "masala",
    "p_spicecraft_mustard": "masala",
    "p_spicecraft_jeera": "masala",
    "p_farmfresh_eggs": "bakery",
    "p_fresh_onion": "vegetables",
    "p_fresh_tomato": "vegetables",
    "p_fresh_potato": "vegetables",
    "p_fresh_coriander": "vegetables",
    "p_fresh_ginger": "vegetables",
    "p_fresh_garlic": "vegetables",
    "p_fresh_banana": "fruits",
    "p_fresh_apple": "fruits",
    "p_hillside_tea": "tea-coffee",
    "p_coorg_coffee": "tea-coffee",
    "p_dailyfresh_bread": "bakery",
    "p_crunchy_marie": "biscuits",
    "p_sunrise_poha": "breakfast",
    "p_clearhome_detergent": "cleaning",
    "p_clearhome_dishgel": "cleaning",
    "p_herbalbloom_soap": "personal",
    "p_herbalbloom_paste": "personal",
    "p_hamper": "gifting",
}

DEFAULT_MAX = {"vegetables": 5, "fruits": 5, "staples": 4, "oil-ghee": 4, "baby": 4, "pet": 3}

# A few alt-spellings for the originals, kept here instead of editing catalogue.json by hand
# (that file is regenerated, originals included, so this is the one place to add a keyword).
ORIGINAL_KEYWORD_ADD = {
    "p_sunrise_atta": ["aata", "gehun ka atta"],
    "p_golden_rice": ["chawal"],
    "p_everyday_toor": ["arhar"],
    "p_fresh_onion": ["pyaz"],
}

TABLE = {
    "vegetables": """
fresh_carrot | Ooty Carrot | Fresh Harvest | carrot, gajjari, ಗಜ್ಜರಿ | 500 g:32; 1 kg:60
fresh_beans | French Beans | Fresh Harvest | beans, huruli kayi, ಬೀನ್ಸ್ | 250 g:22; 500 g:42
fresh_okra | Lady's Finger | Fresh Harvest | okra, ladies finger, bhindi, bende kayi, ಬೆಂಡೆಕಾಯಿ | 250 g:18; 500 g:34
fresh_brinjal | Purple Brinjal | Fresh Harvest | brinjal, baingan, badane kayi, ಬದನೆಕಾಯಿ | 500 g:28; 1 kg:52
fresh_cabbage | Cabbage | Fresh Harvest | cabbage, kosu, ele kosu, ಎಲೆಕೋಸು | 1 pc:35
fresh_cauliflower | Cauliflower | Fresh Harvest | cauliflower, gobi, hookosu, ಹೂಕೋಸು | 1 pc:39
fresh_capsicum | Green Capsicum | Fresh Harvest | capsicum, shimla mirch, donne menasinakai, ದೊಣ್ಣೆ ಮೆಣಸಿನಕಾಯಿ | 250 g:24; 500 g:45
fresh_green_chilli | Green Chilli | Fresh Harvest | green chilli, chilli, hasi menasinakai, ಹಸಿ ಮೆಣಸಿನಕಾಯಿ, mirchi | 100 g:9; 250 g:20
fresh_cucumber | Cucumber | Fresh Harvest | cucumber, southekayi, ಸೌತೆಕಾಯಿ, kheera | 500 g:22
fresh_beetroot | Beetroot | Fresh Harvest | beetroot, beet, ಬೀಟ್ರೂಟ್ | 500 g:30
fresh_drumstick | Drumstick | Fresh Harvest | drumstick, nuggekayi, ನುಗ್ಗೆಕಾಯಿ, moringa | 250 g:29 | oos
fresh_spinach | Spinach | Fresh Harvest | spinach, palak, palak soppu, ಪಾಲಕ್ ಸೊಪ್ಪು, soppu | 1 bunch:25
fresh_methi | Methi Leaves | Fresh Harvest | methi, fenugreek leaves, menthya soppu, ಮೆಂತ್ಯ ಸೊಪ್ಪು, soppu | 1 bunch:20
fresh_curry_leaves | Curry Leaves | Fresh Harvest | curry leaves, karibevu, ಕರಿಬೇವು | 50 g:8
fresh_mint | Mint Leaves | Fresh Harvest | mint, pudina, ಪುದೀನ | 100 g:15
fresh_lemon | Lemon | Fresh Harvest | lemon, nimbe hannu, ನಿಂಬೆ ಹಣ್ಣು, nimbu | 4 pcs:24; 8 pcs:45
fresh_bottle_gourd | Bottle Gourd | Fresh Harvest | bottle gourd, sorekayi, ಸೋರೆಕಾಯಿ, lauki | 1 pc:35
fresh_ridge_gourd | Ridge Gourd | Fresh Harvest | ridge gourd, heerekayi, ಹೀರೆಕಾಯಿ | 500 g:36
fresh_ash_gourd | Ash Gourd | Fresh Harvest | ash gourd, boodu kumbalakayi, ಬೂದು ಕುಂಬಳಕಾಯಿ | 1 kg:39
fresh_sweet_corn | Sweet Corn | Fresh Harvest | sweet corn, corn, jola, ಮುಸುಕಿನ ಜೋಳ | 2 pcs:40
fresh_mushroom | Button Mushroom | Fresh Harvest | mushroom, anabe, ಅಣಬೆ | 200 g:49
fresh_spring_onion | Spring Onion | Fresh Harvest | spring onion, eerulli soppu, ಈರುಳ್ಳಿ ಸೊಪ್ಪು | 1 bunch:22
fresh_peas | Fresh Green Peas | Fresh Harvest | peas, batani, ಬಟಾಣಿ, matar | 250 g:35; 500 g:66
fresh_sweet_potato | Sweet Potato | Fresh Harvest | sweet potato, genasu, ಗೆಣಸು | 500 g:39
""",
    "fruits": """
fresh_orange | Nagpur Orange | Orchard Lane | orange, kittale, ಕಿತ್ತಳೆ | 1 kg:89
fresh_pomegranate | Pomegranate | Orchard Lane | pomegranate, dalimbe, ದಾಳಿಂಬೆ, anar | 500 g:99; 1 kg:189
fresh_papaya | Papaya | Orchard Lane | papaya, pappaya, ಪಪ್ಪಾಯಿ | 1 pc:59
fresh_grapes | Green Grapes | Orchard Lane | grapes, drakshi, ದ್ರಾಕ್ಷಿ | 500 g:79
fresh_watermelon | Watermelon | Orchard Lane | watermelon, kallangadi, ಕಲ್ಲಂಗಡಿ | 1 pc:69
fresh_mango | Alphonso Mango | Orchard Lane | mango, mavina hannu, ಮಾವಿನ ಹಣ್ಣು | 1 kg:249 | oos
fresh_guava | Guava | Orchard Lane | guava, seebe hannu, ಸೀಬೆ ಹಣ್ಣು, peru | 500 g:45
fresh_pineapple | Pineapple | Orchard Lane | pineapple, ananas, ಅನಾನಸ್ | 1 pc:69
fresh_sapota | Sapota | Orchard Lane | sapota, chikoo, ಸಪೋಟ | 500 g:49
fresh_muskmelon | Muskmelon | Orchard Lane | muskmelon, kharbuja, kharbooja | 1 pc:59
fresh_kiwi | Kiwi | Orchard Lane | kiwi | 3 pcs:99
fresh_pear | Green Pear | Orchard Lane | pear, berikai, ಪೇರಳೆ | 4 pcs:119
fresh_tender_coconut | Tender Coconut | Orchard Lane | tender coconut, elaneeru, ಎಳನೀರು | 1 pc:55
fresh_coconut | Coconut | Orchard Lane | coconut, thengina kayi, ತೆಂಗಿನಕಾಯಿ | 1 pc:39
fresh_yelakki_banana | Yelakki Banana | Orchard Lane | banana, yelakki, bale hannu, ಏಲಕ್ಕಿ ಬಾಳೆಹಣ್ಣು | 500 g:45; 1 kg:85
""",
    "dairy": """
kaveri_double_toned | Kaveri Double Toned Milk | Kaveri Dairy | milk, double toned milk, dairy, haalu, ಹಾಲು | 500 ml:25; 1 L:49 | max10
greenmeadow_a2 | Greenmeadow A2 Cow Milk | Greenmeadow | milk, a2 milk, cow milk, dairy, haalu, ಹಾಲು | 500 ml:45; 1 L:85 | max10
kaveri_buttermilk | Kaveri Spiced Buttermilk | Kaveri Dairy | buttermilk, majjige, ಮಜ್ಜಿಗೆ, chaas | 200 ml:12; 1 L:45
greenmeadow_lassi | Greenmeadow Mango Lassi | Greenmeadow | lassi, mango lassi | 200 ml:25; 1 L:90
malnad_cheese_slices | Malnad Cheese Slices | Malnad Farms | cheese, cheese slices | 200 g:115
malnad_cheese_block | Malnad Processed Cheese Block | Malnad Farms | cheese | 200 g:125
greenmeadow_greek_yogurt | Greenmeadow Greek Yogurt | Greenmeadow | yogurt, greek yogurt, curd | 100 g:45; 400 g:159
kaveri_badam_milk | Kaveri Badam Milk | Kaveri Dairy | badam milk, flavoured milk | 200 ml:30
malnad_fresh_cream | Malnad Fresh Cream | Malnad Farms | cream, fresh cream | 250 ml:69
greenmeadow_tofu | Greenmeadow Soya Tofu | Greenmeadow | tofu, soya paneer | 200 g:65
kaveri_khova | Kaveri Khova | Kaveri Dairy | khova, khoa | 200 g:95
kaveri_set_curd | Kaveri Set Curd Cup | Kaveri Dairy | curd, set curd, mosaru, ಮೊಸರು | 200 g:20; 400 g:38
""",
    "bakery": """
dailyfresh_brown_bread | Daily Fresh Brown Bread | Daily Fresh | bread, brown bread, ಬ್ರೆಡ್ | 400 g:50
dailyfresh_multigrain | Daily Fresh Multigrain Bread | Daily Fresh | bread, multigrain bread | 400 g:60
dailyfresh_pav | Daily Fresh Pav | Daily Fresh | pav, buns, bread | 6 pcs:35
dailyfresh_sweet_bun | Daily Fresh Sweet Bun | Daily Fresh | bun, sweet bun | 2 pcs:30
dailyfresh_rusk | Daily Fresh Milk Rusk | Daily Fresh | rusk, toast | 200 g:40; 400 g:75
dailyfresh_cup_cake | Daily Fresh Vanilla Cup Cake | Daily Fresh | cake, cup cake | 6 pcs:60
dailyfresh_garlic_bread | Daily Fresh Garlic Bread | Daily Fresh | garlic bread, bread | 200 g:65
farmfresh_brown_eggs | Farm Fresh Brown Eggs | Farm Fresh | egg, eggs, brown eggs, motte, ಮೊಟ್ಟೆ | 6 pcs:72 | nv
farmfresh_country_eggs | Farm Fresh Country Eggs | Farm Fresh | egg, eggs, country eggs, naati motte, ನಾಟಿ ಮೊಟ್ಟೆ | 6 pcs:90 | nv
""",
    "staples": """
sunrise_maida | Sunrise Maida | Sunrise | maida, all purpose flour, ಮೈದಾ | 500 g:32; 1 kg:60
sunrise_besan | Sunrise Besan | Sunrise | besan, gram flour, kadale hittu, ಕಡಲೆ ಹಿಟ್ಟು | 500 g:62; 1 kg:118
golden_rice_flour | Golden Fields Rice Flour | Golden Fields | rice flour, akki hittu, ಅಕ್ಕಿ ಹಿಟ್ಟು | 500 g:35; 1 kg:65
golden_basmati | Golden Fields Basmati Rice | Golden Fields | rice, basmati, akki, ಅಕ್ಕಿ | 1 kg:149; 5 kg:699
golden_idli_rice | Golden Fields Idli Rice | Golden Fields | rice, idli rice, akki, ಅಕ್ಕಿ | 1 kg:58; 5 kg:275
golden_brown_rice | Golden Fields Brown Rice | Golden Fields | rice, brown rice | 1 kg:119
golden_rajamudi | Golden Fields Rajamudi Rice | Golden Fields | rice, rajamudi, akki, ಅಕ್ಕಿ | 1 kg:89
sunrise_chakki_atta | Sunrise Chakki Fresh Atta | Sunrise | atta, aata, gehun ka atta, wheat flour, godhi hittu, ಗೋಧಿ ಹಿಟ್ಟು | 1 kg:62; 2 kg:120
sunrise_multigrain_atta | Sunrise Multigrain Atta | Sunrise | atta, multigrain atta | 1 kg:79; 5 kg:369
everyday_masoor | Everyday Select Masoor Dal | Everyday Select | dal, masoor dal, red lentil, ಮಸೂರ್ ಬೇಳೆ | 500 g:59; 1 kg:112
everyday_kabuli | Everyday Select Kabuli Chana | Everyday Select | chana, chickpeas, kabuli kadale, ಕಡಲೆ | 500 g:79; 1 kg:152
everyday_rajma | Everyday Select Rajma | Everyday Select | rajma, kidney beans | 500 g:89
everyday_green_moong | Everyday Select Whole Green Moong | Everyday Select | moong, green gram, hesaru kalu, ಹೆಸರು ಕಾಳು | 500 g:69
everyday_horse_gram | Everyday Select Horse Gram | Everyday Select | horse gram, hurali, ಹುರುಳಿ | 500 g:55
everyday_groundnut | Everyday Select Groundnut | Everyday Select | groundnut, peanut, kadalekayi, shenga, ಕಡಲೆಕಾಯಿ | 500 g:85; 1 kg:165
everyday_roasted_gram | Everyday Select Roasted Gram | Everyday Select | roasted gram, hurigadale, ಹುರಿಗಡಲೆ, dalia | 500 g:65
sunrise_sabudana | Sunrise Sabudana | Sunrise | sabudana, sago, sabbakki, ಸಬ್ಬಕ್ಕಿ | 500 g:55
golden_jowar | Golden Fields Jowar Flour | Golden Fields | jowar, jola hittu, ಜೋಳದ ಹಿಟ್ಟು | 1 kg:69
golden_foxtail | Golden Fields Foxtail Millet | Golden Fields | millet, foxtail millet, navane, ನವಣೆ | 500 g:75 | oos
""",
    "oil-ghee": """
brightfield_rice_bran | Brightfield Rice Bran Oil | Brightfield | oil, rice bran oil, enne, ಎಣ್ಣೆ | 1 L:159; 5 L:779
brightfield_mustard | Brightfield Kachi Ghani Mustard Oil | Brightfield | oil, mustard oil, sasive enne | 1 L:179
brightfield_coconut | Brightfield Coconut Oil | Brightfield | oil, coconut oil, kobbari enne, ಕೊಬ್ಬರಿ ಎಣ್ಣೆ | 500 ml:139; 1 L:269
brightfield_gingelly | Brightfield Gingelly Oil | Brightfield | oil, sesame oil, gingelly oil, ellu enne, ಎಳ್ಳೆಣ್ಣೆ | 500 ml:159; 1 L:299
brightfield_olive | Brightfield Extra Light Olive Oil | Brightfield | oil, olive oil | 500 ml:449
malnad_buffalo_ghee | Malnad Buffalo Ghee | Malnad Farms | ghee, tuppa, ತುಪ್ಪ | 500 ml:299; 1 L:579
""",
    "masala": """
spicecraft_coriander | Spicecraft Coriander Powder | Spicecraft | coriander powder, dhania powder, kothambari pudi, ಕೊತ್ತಂಬರಿ ಪುಡಿ | 100 g:32; 200 g:60
spicecraft_garam | Spicecraft Garam Masala | Spicecraft | garam masala, masala | 100 g:69
spicecraft_sambar | Spicecraft Sambar Powder | Spicecraft | sambar powder, sambar pudi, ಸಾಂಬಾರ್ ಪುಡಿ | 100 g:52; 200 g:99
spicecraft_rasam | Spicecraft Rasam Powder | Spicecraft | rasam powder, saaru pudi, ಸಾರಿನ ಪುಡಿ | 100 g:49
spicecraft_chicken_masala | Spicecraft Chicken Masala | Spicecraft | chicken masala, masala | 100 g:65
mysuru_bisibele | Mysuru Masala Mane Bisibele Bath Powder | Mysuru Masala Mane | bisibele bath powder, bisi bele | 100 g:58
mysuru_puliyogare | Mysuru Masala Mane Puliyogare Powder | Mysuru Masala Mane | puliyogare powder, tamarind rice | 100 g:55
mysuru_vangibath | Mysuru Masala Mane Vangibath Powder | Mysuru Masala Mane | vangibath powder, vangi bath | 100 g:55
spicecraft_pepper | Spicecraft Black Pepper | Spicecraft | pepper, black pepper, menasu, ಮೆಣಸು, kali mirch | 50 g:79; 100 g:149
spicecraft_methi_seeds | Spicecraft Fenugreek Seeds | Spicecraft | fenugreek seeds, methi seeds, menthya, ಮೆಂತ್ಯ | 100 g:29
spicecraft_hing | Spicecraft Asafoetida | Spicecraft | hing, asafoetida, ingu, ಇಂಗು | 50 g:89
spicecraft_cloves | Spicecraft Cloves | Spicecraft | cloves, lavanga, ಲವಂಗ | 50 g:85
spicecraft_cardamom | Spicecraft Green Cardamom | Spicecraft | cardamom, elakki, ಏಲಕ್ಕಿ, elaichi | 25 g:115
spicecraft_cinnamon | Spicecraft Cinnamon | Spicecraft | cinnamon, chakke, ಚಕ್ಕೆ, dalchini | 50 g:55
mysuru_tamarind | Mysuru Masala Mane Tamarind | Mysuru Masala Mane | tamarind, hunase hannu, ಹುಣಸೆ ಹಣ್ಣು, imli | 250 g:59; 500 g:109
mysuru_byadagi | Mysuru Masala Mane Byadagi Chilli | Mysuru Masala Mane | dry red chilli, byadagi chilli, ಬ್ಯಾಡಗಿ ಮೆಣಸಿನಕಾಯಿ | 100 g:49; 250 g:115
spicecraft_kashmiri | Spicecraft Kashmiri Chilli Powder | Spicecraft | kashmiri chilli powder, chilli powder | 100 g:69
spicecraft_pav_bhaji | Spicecraft Pav Bhaji Masala | Spicecraft | pav bhaji masala, masala | 100 g:62
""",
    "sugar-salt": """
sweetway_brown_sugar | Sweetway Brown Sugar | Sweetway | brown sugar, sugar | 500 g:65
sweetway_sulphurless | Sweetway Sulphurless Sugar | Sweetway | sugar, sakkare, ಸಕ್ಕರೆ | 1 kg:58; 5 kg:275
sweetway_jaggery_powder | Sweetway Jaggery Powder | Sweetway | jaggery powder, bella pudi, ಬೆಲ್ಲದ ಪುಡಿ | 500 g:69; 1 kg:129
sweetway_palm_jaggery | Sweetway Palm Jaggery | Sweetway | palm jaggery, taati bella | 500 g:120
saltmark_rock_salt | Saltmark Rock Salt | Saltmark | rock salt, sendha namak, salt | 500 g:45
saltmark_black_salt | Saltmark Black Salt | Saltmark | black salt, kala namak, salt | 100 g:25
saltmark_crystal_salt | Saltmark Crystal Salt | Saltmark | crystal salt, kallu uppu, ಕಲ್ಲುಪ್ಪು, salt | 1 kg:22
sweetway_honey | Sweetway Pure Honey | Sweetway | honey, jenu tuppa, ಜೇನುತುಪ್ಪ | 250 g:125; 500 g:229
sweetway_misri | Sweetway Rock Sugar | Sweetway | rock sugar, misri, kallu sakkare, ಕಲ್ಲುಸಕ್ಕರೆ | 200 g:45
""",
    "breakfast": """
morningbowl_cornflakes | Morning Bowl Corn Flakes | Morning Bowl | cornflakes, corn flakes, cereal | 250 g:110; 475 g:199
morningbowl_oats | Morning Bowl Rolled Oats | Morning Bowl | oats, rolled oats | 500 g:115; 1 kg:209
morningbowl_muesli | Morning Bowl Fruit and Nut Muesli | Morning Bowl | muesli, cereal | 500 g:299
morningbowl_choco_fills | Morning Bowl Choco Fills | Morning Bowl | chocos, cereal, chocolate | 250 g:149
morningbowl_peanut_butter | Morning Bowl Crunchy Peanut Butter | Morning Bowl | peanut butter | 340 g:169
morningbowl_jam | Morning Bowl Mixed Fruit Jam | Morning Bowl | jam, fruit jam | 200 g:75; 500 g:159
sunrise_vermicelli | Sunrise Roasted Vermicelli | Sunrise | vermicelli, shavige, ಶಾವಿಗೆ, semiya | 400 g:38
sunrise_idli_rava | Sunrise Idli Rava | Sunrise | idli rava, rava, ರವೆ | 500 g:42; 1 kg:80
quickpot_rava_idli_mix | QuickPot Rava Idli Mix | QuickPot | idli mix, rava idli | 500 g:110
quickpot_dosa_mix | QuickPot Crispy Dosa Mix | QuickPot | dosa mix, dose | 500 g:105
dailyfresh_dosa_batter | Daily Fresh Idli Dosa Batter | Daily Fresh | batter, idli batter, dosa batter, dose hittu, ದೋಸೆ ಹಿಟ್ಟು | 1 kg:85
""",
    "tea-coffee": """
hillside_green_tea | Hillside Green Tea Bags | Hillside | green tea, tea bags, tea | 25 pcs:149
hillside_dip_tea | Hillside Dip Tea Bags | Hillside | tea bags, tea, chai | 50 pcs:139
hillside_masala_chai | Hillside Masala Chai | Hillside | masala chai, tea, chai, tea powder | 250 g:145
coorg_instant | Coorg Mist Instant Coffee | Coorg Mist | instant coffee, coffee | 50 g:149; 100 g:279
coorg_chicory_blend | Coorg Mist Coffee Chicory Blend | Coorg Mist | coffee, filter coffee, kaapi pudi, ಕಾಫಿ ಪುಡಿ | 500 g:239
coorg_arabica_beans | Coorg Mist Arabica Beans | Coorg Mist | coffee beans, coffee | 250 g:349
vitalyn_malt | Vitalyn Malt Health Drink | Vitalyn | malt, health drink | 500 g:249
vitalyn_choco | Vitalyn Choco Health Drink | Vitalyn | chocolate drink, health drink | 500 g:229
""",
    "snacks": """
munchbox_salted_chips | Munchbox Classic Salted Chips | Munchbox | chips, potato chips | 52 g:20; 90 g:40
munchbox_masala_chips | Munchbox Masala Chips | Munchbox | chips, masala chips | 52 g:20; 90 g:40 | sponsored
munchbox_banana_chips | Munchbox Kerala Banana Chips | Munchbox | banana chips, chips | 150 g:70
munchbox_nachos | Munchbox Cheese Nachos | Munchbox | nachos, chips | 150 g:60
munchbox_popcorn | Munchbox Butter Popcorn | Munchbox | popcorn | 3 x 30 g:75
munchbox_makhana | Munchbox Peri Peri Makhana | Munchbox | makhana, fox nuts | 70 g:99
mysuru_mithai_mixture | Mysore Mithai House Khara Mixture | Mysore Mithai House | mixture, namkeen, khara | 200 g:55; 400 g:105
mysuru_mithai_bhujia | Mysore Mithai House Aloo Bhujia | Mysore Mithai House | bhujia, namkeen | 200 g:52
mysuru_mithai_chakli | Mysore Mithai House Rice Chakli | Mysore Mithai House | chakli, chakkuli, ಚಕ್ಕುಲಿ | 200 g:65
mysuru_mithai_nippattu | Mysore Mithai House Nippattu | Mysore Mithai House | nippattu, ನಿಪ್ಪಟ್ಟು | 200 g:60
mysuru_mithai_kodubale | Mysore Mithai House Kodubale | Mysore Mithai House | kodubale, ಕೋಡುಬಳೆ | 200 g:60
munchbox_masala_peanuts | Munchbox Masala Peanuts | Munchbox | peanuts, masala peanuts, kadalekayi | 150 g:45
munchbox_khakhra | Munchbox Methi Khakhra | Munchbox | khakhra | 200 g:75
""",
    "biscuits": """
crunchy_glucose | Crunchy Glucose Biscuits | Crunchy | biscuit, biscuits, glucose, ಬಿಸ್ಕೆಟ್ | 200 g:20; 800 g:85
crunchy_choco_cream | Crunchy Chocolate Cream Biscuits | Crunchy | biscuit, cream biscuit, chocolate | 120 g:30 | sponsored
crunchy_salted_crackers | Crunchy Salted Crackers | Crunchy | crackers, biscuit, salt biscuit | 150 g:30
crunchy_coconut | Crunchy Coconut Biscuits | Crunchy | biscuit, coconut biscuit | 200 g:35
bakewell_butter_cookies | Bakewell Bay Butter Cookies | Bakewell Bay | cookies, butter cookies | 200 g:60
bakewell_digestive | Bakewell Bay Digestive Biscuits | Bakewell Bay | biscuit, digestive | 250 g:80
bakewell_choco_chip | Bakewell Bay Choco Chip Cookies | Bakewell Bay | cookies, choco chip | 150 g:65
bakewell_nankhatai | Bakewell Bay Nankhatai | Bakewell Bay | nankhatai, cookies | 200 g:75
bakewell_oats_cookies | Bakewell Bay Oats Cookies | Bakewell Bay | cookies, oats cookies | 150 g:55
""",
    "sweets": """
mysuru_mithai_mysore_pak | Mysore Mithai House Mysore Pak | Mysore Mithai House | mysore pak, sweet, ಮೈಸೂರು ಪಾಕ್ | 250 g:180
mysuru_mithai_dharwad_peda | Mysore Mithai House Dharwad Peda | Mysore Mithai House | peda, dharwad peda, sweet | 250 g:160
mysuru_mithai_gulab_jamun | Mysore Mithai House Gulab Jamun Tin | Mysore Mithai House | gulab jamun, jamoon, sweet | 1 kg:249
mysuru_mithai_rasgulla | Mysore Mithai House Rasgulla Tin | Mysore Mithai House | rasgulla, sweet | 1 kg:229
mysuru_mithai_kaju_katli | Mysore Mithai House Kaju Katli | Mysore Mithai House | kaju katli, kaju barfi, sweet | 250 g:299
mysuru_mithai_chikki | Mysore Mithai House Peanut Chikki | Mysore Mithai House | chikki, kadalekai mithai | 200 g:60
cocoabay_milk | Cocoa Bay Milk Chocolate | Cocoa Bay | chocolate, milk chocolate | 50 g:50; 150 g:140
cocoabay_dark | Cocoa Bay Dark Chocolate 70% | Cocoa Bay | chocolate, dark chocolate | 100 g:149
cocoabay_wafer | Cocoa Bay Choco Wafer | Cocoa Bay | wafer, chocolate | 4 x 37 g:80
cocoabay_candy | Cocoa Bay Fruity Candy | Cocoa Bay | candy, toffee | 50 pcs:95
greenmeadow_vanilla_ice_cream | Greenmeadow Vanilla Ice Cream | Greenmeadow | ice cream, vanilla | 700 ml:199 | sponsored
greenmeadow_kulfi | Greenmeadow Malai Kulfi | Greenmeadow | kulfi, ice cream | 4 pcs:120
""",
    "instant": """
quickpot_masala_noodles | QuickPot Masala Noodles | QuickPot | noodles, instant noodles | 70 g:14; 4 x 70 g:56
quickpot_atta_noodles | QuickPot Atta Noodles | QuickPot | noodles, atta noodles | 4 x 70 g:68
quickpot_cup_noodles | QuickPot Cup Noodles | QuickPot | noodles, cup noodles | 70 g:50
quickpot_penne | QuickPot Penne Pasta | QuickPot | pasta, penne | 500 g:99
quickpot_macaroni | QuickPot Macaroni | QuickPot | pasta, macaroni | 400 g:65
quickpot_tomato_soup | QuickPot Tomato Soup Mix | QuickPot | soup, tomato soup | 53 g:60
quickpot_instant_upma | QuickPot Instant Upma | QuickPot | upma, instant upma | 200 g:75
quickpot_poha_cup | QuickPot Instant Poha Cup | QuickPot | poha, instant poha | 80 g:45
quickpot_dal_makhani | QuickPot Ready to Eat Dal Makhani | QuickPot | ready to eat, dal makhani | 300 g:125
quickpot_bisibelebath | QuickPot Ready to Eat Bisibelebath | QuickPot | ready to eat, bisibelebath | 300 g:110
quickpot_malabar_paratha | QuickPot Frozen Malabar Paratha | QuickPot | paratha, frozen | 5 pcs:99
quickpot_frozen_peas | QuickPot Frozen Green Peas | QuickPot | peas, frozen peas, batani, ಬಟಾಣಿ | 500 g:89; 1 kg:169
quickpot_french_fries | QuickPot Frozen French Fries | QuickPot | fries, french fries, frozen | 400 g:99
quickpot_veg_nuggets | QuickPot Veg Nuggets | QuickPot | nuggets, veg nuggets, frozen | 400 g:149
quickpot_chicken_nuggets | QuickPot Chicken Nuggets | QuickPot | nuggets, chicken nuggets, chicken, frozen | 400 g:229 | nv
""",
    "sauces": """
tangytree_ketchup | Tangy Tree Tomato Ketchup | Tangy Tree | ketchup, tomato sauce, sauce | 500 g:110; 1 kg:189
tangytree_green_chilli_sauce | Tangy Tree Green Chilli Sauce | Tangy Tree | chilli sauce, sauce | 200 g:65
tangytree_soy | Tangy Tree Soy Sauce | Tangy Tree | soy sauce, sauce | 200 ml:55
tangytree_vinegar | Tangy Tree Synthetic Vinegar | Tangy Tree | vinegar | 610 ml:45
tangytree_mayo | Tangy Tree Veg Mayonnaise | Tangy Tree | mayonnaise, mayo | 250 g:99
tangytree_schezwan | Tangy Tree Schezwan Chutney | Tangy Tree | schezwan, chutney, sauce | 250 g:115
tangytree_pasta_sauce | Tangy Tree Pasta Sauce | Tangy Tree | pasta sauce, sauce | 400 g:179
uppinakayi_mango | Uppinakayi Co Mango Pickle | Uppinakayi Co | pickle, mango pickle, uppinakayi, ಉಪ್ಪಿನಕಾಯಿ, mavinakayi | 300 g:115; 1 kg:345
uppinakayi_lemon | Uppinakayi Co Lemon Pickle | Uppinakayi Co | pickle, lemon pickle, uppinakayi, ಉಪ್ಪಿನಕಾಯಿ | 300 g:105
uppinakayi_mixed | Uppinakayi Co Mixed Veg Pickle | Uppinakayi Co | pickle, mixed pickle, uppinakayi | 300 g:110
uppinakayi_gongura | Uppinakayi Co Gongura Pickle | Uppinakayi Co | pickle, gongura | 300 g:135
uppinakayi_chutney_pudi | Uppinakayi Co Shenga Chutney Pudi | Uppinakayi Co | chutney powder, chutney pudi, ಚಟ್ನಿ ಪುಡಿ | 200 g:79
""",
    "dry-fruits": """
royal_cashew | Royal Harvest Cashews | Royal Harvest | cashew, godambi, ಗೋಡಂಬಿ, kaju, dry fruits | 100 g:115; 250 g:279; 500 g:540
royal_almond | Royal Harvest Almonds | Royal Harvest | almond, badam, ಬಾದಾಮಿ, dry fruits | 100 g:99; 250 g:239; 500 g:465
royal_raisin | Royal Harvest Raisins | Royal Harvest | raisins, ona drakshi, ಒಣ ದ್ರಾಕ್ಷಿ, kishmish, dry fruits | 100 g:55; 250 g:129
royal_walnut | Royal Harvest Walnut Kernels | Royal Harvest | walnut, akhrot, dry fruits | 100 g:145; 250 g:349
royal_pista | Royal Harvest Salted Pistachios | Royal Harvest | pista, pistachio, dry fruits | 100 g:189; 250 g:459
royal_dates | Royal Harvest Seedless Dates | Royal Harvest | dates, kharjura, ಖರ್ಜೂರ | 250 g:120; 500 g:225
royal_figs | Royal Harvest Dried Figs | Royal Harvest | figs, anjeer, dry fruits | 200 g:299 | oos
royal_seeds | Royal Harvest Mixed Seeds | Royal Harvest | seeds, flax seeds, chia seeds | 200 g:149
royal_dry_coconut | Royal Harvest Dry Coconut | Royal Harvest | dry coconut, kobbari, ಕೊಬ್ಬರಿ | 250 g:95
""",
    "drinks": """
fizzup_cola | Fizzup Cola | Fizzup | cola, soft drink, cold drink | 300 ml:20; 750 ml:40; 2 L:95 | oos3
fizzup_lemon | Fizzup Lemon Lime | Fizzup | lemon drink, soft drink, cold drink | 750 ml:40; 2 L:95
fizzup_orange | Fizzup Orange | Fizzup | orange drink, soft drink, cold drink | 750 ml:40
fizzup_soda | Fizzup Club Soda | Fizzup | soda, club soda | 750 ml:25
fizzup_ginger_ale | Fizzup Ginger Ale | Fizzup | ginger ale, soft drink | 300 ml:45
orchard_mango_drink | Orchard Lane Mango Drink | Orchard Lane | mango drink, mango juice, juice | 600 ml:38; 1.2 L:72
orchard_mixed_fruit | Orchard Lane Mixed Fruit Juice | Orchard Lane | juice, mixed fruit juice | 1 L:115
orchard_orange_juice | Orchard Lane Orange Juice | Orchard Lane | juice, orange juice | 1 L:125
orchard_apple_juice | Orchard Lane Apple Juice | Orchard Lane | juice, apple juice | 1 L:130
coolsip_coconut_water | Coolsip Tender Coconut Water | Coolsip | coconut water, elaneeru | 200 ml:45; 1 L:159
coolsip_water | Coolsip Packaged Drinking Water | Coolsip | water, drinking water, neeru, ನೀರು | 1 L:20; 5 L:75; 20 L:90 | max4
coolsip_energy | Coolsip Energy Drink | Coolsip | energy drink | 250 ml:115
coolsip_rose_syrup | Coolsip Rose Sherbet Syrup | Coolsip | rose syrup, sherbet | 750 ml:145
coolsip_iced_tea | Coolsip Lemon Iced Tea | Coolsip | iced tea, lemon tea | 350 ml:45
""",
    "baby": """
littlesprout_diapers_m | Little Sprout Diaper Pants Medium | Little Sprout | diapers, diaper pants | 20 pcs:349; 56 pcs:899
littlesprout_diapers_l | Little Sprout Diaper Pants Large | Little Sprout | diapers, diaper pants | 18 pcs:349; 50 pcs:899
littlesprout_wipes | Little Sprout Baby Wipes | Little Sprout | wipes, baby wipes | 72 pcs:149
littlesprout_lotion | Little Sprout Baby Lotion | Little Sprout | baby lotion, lotion | 200 ml:199
littlesprout_massage_oil | Little Sprout Baby Massage Oil | Little Sprout | baby oil, massage oil | 200 ml:179
littlesprout_soap | Little Sprout Baby Soap | Little Sprout | baby soap, soap | 75 g:65
littlesprout_cereal | Little Sprout Baby Cereal Wheat Apple | Little Sprout | baby food, baby cereal | 300 g:259
littlesprout_powder | Little Sprout Baby Powder | Little Sprout | baby powder, powder | 200 g:169
""",
    "personal": """
herbalbloom_shampoo | HerbalBloom Anti-Dandruff Shampoo | HerbalBloom | shampoo | 180 ml:165; 340 ml:299
herbalbloom_conditioner | HerbalBloom Smooth Conditioner | HerbalBloom | conditioner | 180 ml:199
herbalbloom_hair_oil | HerbalBloom Coconut Hair Oil | HerbalBloom | hair oil, kobbari enne, coconut oil | 200 ml:95; 500 ml:215
herbalbloom_toothbrush | HerbalBloom Soft Toothbrush | HerbalBloom | toothbrush, brush | 4 pcs:99
herbalbloom_body_lotion | HerbalBloom Cocoa Body Lotion | HerbalBloom | body lotion, lotion | 400 ml:299
neemsy_face_wash | Neemsy Neem Face Wash | Neemsy | face wash | 100 ml:145
neemsy_hand_wash | Neemsy Hand Wash Refill | Neemsy | hand wash, handwash | 750 ml:99
neemsy_deo | Neemsy Fresh Deodorant | Neemsy | deodorant, deo | 150 ml:199
neemsy_pads | Neemsy Sanitary Pads XL | Neemsy | sanitary pads, pads | 15 pcs:149; 30 pcs:279
neemsy_mouthwash | Neemsy Mouthwash | Neemsy | mouthwash | 250 ml:129
neemsy_talc | Neemsy Cool Talc | Neemsy | talc, powder | 100 g:85
smoothedge_razor | Smoothedge Shaving Razor | Smoothedge | razor, shaving | 3 pcs:149
smoothedge_foam | Smoothedge Shaving Foam | Smoothedge | shaving foam, shaving | 200 g:179
softly_tissues | Softly Facial Tissues | Softly | tissues, tissue | 100 pulls:79
""",
    "cleaning": """
clearhome_liquid_detergent | ClearHome Liquid Detergent | ClearHome | liquid detergent, detergent | 1 L:199; 2 L:379
clearhome_detergent_bar | ClearHome Detergent Bar | ClearHome | detergent bar, washing soap, batte sopu | 4 x 200 g:72
clearhome_dish_bar | ClearHome Dishwash Bar | ClearHome | dishwash bar, vessel soap, paatre soap | 500 g:45
clearhome_floor_cleaner | ClearHome Lavender Floor Cleaner | ClearHome | floor cleaner | 1 L:179; 2 L:329
clearhome_toilet_cleaner | ClearHome Toilet Cleaner | ClearHome | toilet cleaner | 500 ml:99; 1 L:185
clearhome_glass_cleaner | ClearHome Glass Cleaner | ClearHome | glass cleaner | 500 ml:99
clearhome_fabric_conditioner | ClearHome Fabric Conditioner | ClearHome | fabric conditioner | 860 ml:229
clearhome_naphthalene | ClearHome Naphthalene Balls | ClearHome | naphthalene balls | 200 g:65
sparklenest_scrubber | Sparkle Nest Steel Scrubber | Sparkle Nest | scrubber, steel wool | 3 pcs:45
sparklenest_sponge | Sparkle Nest Scrub Sponge | Sparkle Nest | sponge, scrub pad | 3 pcs:60
sparklenest_garbage_bags | Sparkle Nest Garbage Bags Medium | Sparkle Nest | garbage bags, dustbin bags | 30 pcs:99
sparklenest_mop_refill | Sparkle Nest Spin Mop Refill | Sparkle Nest | mop, mop refill | 1 pc:149
sparklenest_broom | Sparkle Nest Soft Broom | Sparkle Nest | broom, porake, ಪೊರಕೆ | 1 pc:129
sparklenest_mosquito_coil | Sparkle Nest Mosquito Coil | Sparkle Nest | mosquito coil | 10 pcs:45
sparklenest_mosquito_refill | Sparkle Nest Mosquito Repellent Refill | Sparkle Nest | mosquito repellent, refill | 45 ml:85
""",
    "kitchen": """
homenest_foil | HomeNest Aluminium Foil | HomeNest | aluminium foil, foil | 9 m:99
homenest_cling_film | HomeNest Cling Film | HomeNest | cling film, wrap | 30 m:149
homenest_kitchen_towel | HomeNest Kitchen Towel Roll | HomeNest | kitchen towel, tissue roll | 2 rolls:99
homenest_matches | HomeNest Safety Matches | HomeNest | matches, matchbox, benki potna | 10 boxes:20
homenest_gas_lighter | HomeNest Gas Lighter | HomeNest | gas lighter, lighter | 1 pc:99
homenest_candles | HomeNest White Candles | HomeNest | candles, candle, mombatti | 6 pcs:40
homenest_led_bulb | HomeNest LED Bulb 9 W | HomeNest | led bulb, bulb | 1 pc:99
homenest_batteries | HomeNest AA Batteries | HomeNest | batteries, battery, aa cells | 4 pcs:80
homenest_zip_bags | HomeNest Zip Lock Bags | HomeNest | zip lock bags, storage bags | 20 pcs:99
homenest_paper_plates | HomeNest Paper Plates | HomeNest | paper plates, plates | 25 pcs:60
homenest_paper_cups | HomeNest Paper Cups | HomeNest | paper cups, cups | 50 pcs:65
homenest_steel_bottle | HomeNest Steel Water Bottle | HomeNest | water bottle, bottle | 1 L:349
homenest_pen | HomeNest Ballpoint Pen Pack | HomeNest | pen, pens, ball pen, stationery | 5 pcs:40
homenest_pencil | HomeNest HB Pencil Pack | HomeNest | pencil, pencils, stationery | 10 pcs:35
homenest_notebook | HomeNest Single Line Notebook | HomeNest | notebook, book, stationery, pustaka, ಪುಸ್ತಕ | 1 pc:45
homenest_eraser | HomeNest Eraser Pack | HomeNest | eraser, rubber, stationery | 4 pcs:20
homenest_sharpener | HomeNest Pencil Sharpener | HomeNest | sharpener, stationery | 2 pcs:25
homenest_geometry_box | HomeNest Geometry Box | HomeNest | geometry box, compass box, stationery | 1 pc:85
homenest_glue_stick | HomeNest Glue Stick | HomeNest | glue, glue stick, gum, stationery | 2 pcs:40
homenest_stapler | HomeNest Mini Stapler | HomeNest | stapler, stationery | 1 pc:75
homenest_sketch_pens | HomeNest Sketch Pens Set | HomeNest | sketch pens, colour pens, stationery | 12 pcs:99
homenest_chart_paper | HomeNest Chart Paper | HomeNest | chart paper, stationery | 5 sheets:45
""",
    "pooja": """
gopura_agarbatti | Gopura Sandal Agarbatti | Gopura | agarbatti, incense sticks, oodubatti, ಊದುಬತ್ತಿ | 120 sticks:75
gopura_camphor | Gopura Camphor | Gopura | camphor, karpoora, ಕರ್ಪೂರ | 50 g:65; 100 g:120
gopura_lamp_oil | Gopura Deepam Lamp Oil | Gopura | lamp oil, deepa enne, ದೀಪದ ಎಣ್ಣೆ | 500 ml:95; 1 L:179
gopura_cotton_wicks | Gopura Cotton Wicks | Gopura | cotton wicks, batti, ಬತ್ತಿ | 100 pcs:25
gopura_kumkum | Gopura Kumkum | Gopura | kumkum, kumkuma, ಕುಂಕುಮ | 50 g:30
gopura_dhoop | Gopura Dhoop Cones | Gopura | dhoop, dhoop cones | 20 pcs:50
gopura_marigold | Gopura Fresh Marigold Flowers | Gopura | flowers, marigold, hoovu, ಹೂವು, chendu hoovu | 250 g:40
gopura_betel_leaves | Gopura Betel Leaves | Gopura | betel leaves, veelyadele, ವೀಳ್ಯದೆಲೆ, paan | 20 pcs:30
gopura_jasmine | Gopura Jasmine String | Gopura | jasmine, mallige hoovu, ಮಲ್ಲಿಗೆ, flowers | 2 m:60
""",
    "pet": """
tailwag_dog_adult | Tailwag Adult Dog Food Chicken | Tailwag | dog food, pet food | 1.2 kg:349; 3 kg:799 | nv
tailwag_puppy | Tailwag Puppy Food Chicken and Milk | Tailwag | puppy food, dog food | 1.2 kg:399 | nv
tailwag_cat | Tailwag Cat Food Ocean Fish | Tailwag | cat food, pet food | 1.2 kg:429 | nv
tailwag_cat_litter | Tailwag Clumping Cat Litter | Tailwag | cat litter | 5 kg:399
tailwag_dental_sticks | Tailwag Dog Dental Sticks | Tailwag | dog treats, dental sticks | 7 pcs:99
tailwag_dog_gravy | Tailwag Dog Gravy Chicken | Tailwag | dog food, gravy | 6 x 70 g:210 | nv
""",
    "gifting": """
royal_gift_box | Royal Harvest Dry Fruit Gift Box | Royal Harvest | gift, gift box, dry fruits | 500 g:799 | max2
cocoabay_gift_pack | Cocoa Bay Chocolate Gift Pack | Cocoa Bay | gift, chocolate gift | 250 g:399 | max2
gopura_diya_set | Gopura Decorative Diya Set | Gopura | diya, diya set, deepa, gift | 6 pcs:249 | max2
""",
}

DISCOUNTS = (0, 0, 5, 8, 10, 12, 15, 18, 20, 22, 25, 30, 35)

# Multi-brand families: a real grocery app stocks several brands of the same staple. One
# family (what it is, its synonyms, its packs) becomes FAMILY_BRANDS products, one per brand,
# instead of typing every line by hand. This is what takes the catalogue from about 320 to
# about 1,000, and gives search ("atta", "soap") a real shelf of choices to rank. New slugs
# are prefixed mb_ so they can never collide with a hand-written row above.
BRAND_NAMES = [
    "Harvest King", "Annapurna Gold", "Farmland Fresh", "Wheatland Mills", "Nandika Foods",
    "Suprabha", "Shubhodaya", "Trueleaf", "Namma Mart Select", "Ananya Organics",
    "Amrutha Dairy", "Gokul Fresh", "Sahyadri Farms", "Lakshmi Agro", "Bharath Classic",
    "Vaibhav Foods", "Sri Krishna Stores", "Mangala Mills", "Chaitra Agro", "Sanjeevani",
]  # fmt: skip
FAMILY_BRANDS = 16  # brands per family

# (category, slug, name, keywords, [(pack, rupees), ...], flags)
FAMILIES: list[tuple[str, str, str, str, list[tuple[str, int]], str]] = [
    ("staples", "atta", "Whole Wheat Atta", "atta, aata, wheat flour, godhi hittu, ಗೋಧಿ ಹಿಟ್ಟು", [("1 kg", 58), ("5 kg", 275)], ""),
    ("staples", "basmati", "Basmati Rice", "rice, basmati, akki, chawal, ಅಕ್ಕಿ", [("1 kg", 148), ("5 kg", 695)], ""),
    ("staples", "toor_dal", "Toor Dal", "dal, toor dal, tuvar, togari bele, ಟೊಗರಿ ಬೇಳೆ", [("500 g", 68), ("1 kg", 129)], ""),
    ("staples", "moong_dal", "Moong Dal", "dal, moong dal, hesaru bele, ಹೆಸರು ಬೇಳೆ", [("500 g", 72)], ""),
    ("oil-ghee", "sunflower_oil", "Refined Sunflower Oil", "oil, sunflower oil, enne, ಎಣ್ಣೆ", [("1 L", 162), ("5 L", 789)], ""),
    ("oil-ghee", "ghee", "Pure Ghee", "ghee, tuppa, ತುಪ್ಪ", [("500 ml", 305), ("1 L", 585)], ""),
    ("dairy", "toned_milk", "Toned Milk", "milk, dairy, haalu, ಹಾಲು", [("500 ml", 27), ("1 L", 53)], ""),
    ("dairy", "curd", "Fresh Curd", "curd, yogurt, mosaru, ಮೊಸರು", [("400 g", 35), ("1 kg", 66)], ""),
    ("dairy", "paneer", "Fresh Paneer", "paneer, cottage cheese, ಪನೀರ್", [("200 g", 89)], ""),
    ("dairy", "butter", "Salted Butter", "butter, benne, ಬೆಣ್ಣೆ", [("100 g", 58)], ""),
    ("masala", "turmeric", "Turmeric Powder", "turmeric, haldi, arishina, ಅರಿಶಿನ", [("100 g", 35)], ""),
    ("masala", "chilli_powder", "Red Chilli Powder", "chilli powder, menasinakayi pudi, ಮೆಣಸಿನಕಾಯಿ ಪುಡಿ", [("100 g", 45)], ""),
    ("masala", "garam_masala2", "Garam Masala", "garam masala, masala", [("100 g", 69)], ""),
    ("sugar-salt", "sugar", "Sugar", "sugar, sakkare, ಸಕ್ಕರೆ", [("1 kg", 58)], ""),
    ("sugar-salt", "salt", "Iodised Salt", "salt, uppu, ಉಪ್ಪು", [("1 kg", 26)], ""),
    ("breakfast", "cornflakes2", "Corn Flakes", "cornflakes, corn flakes, cereal", [("250 g", 110)], ""),
    ("breakfast", "oats2", "Rolled Oats", "oats, rolled oats", [("500 g", 115)], ""),
    ("tea-coffee", "tea_powder", "Tea Powder", "tea, chai, tea powder", [("250 g", 135)], ""),
    ("tea-coffee", "instant_coffee2", "Instant Coffee", "coffee, instant coffee, kaapi, ಕಾಫಿ", [("50 g", 145)], ""),
    ("snacks", "potato_chips2", "Potato Chips", "chips, potato chips", [("52 g", 20)], ""),
    ("snacks", "namkeen2", "Namkeen Mixture", "mixture, namkeen, khara", [("200 g", 55)], ""),
    ("biscuits", "glucose_biscuit2", "Glucose Biscuits", "biscuit, biscuits, glucose, ಬಿಸ್ಕೆಟ್", [("200 g", 20)], ""),
    ("biscuits", "cream_biscuit2", "Cream Biscuits", "biscuit, cream biscuit", [("120 g", 30)], ""),
    ("sweets", "milk_chocolate2", "Milk Chocolate", "chocolate, milk chocolate", [("50 g", 50)], ""),
    ("sweets", "vanilla_icecream2", "Vanilla Ice Cream", "ice cream, vanilla", [("700 ml", 199)], ""),
    ("instant", "masala_noodles2", "Masala Noodles", "noodles, instant noodles", [("70 g", 14)], ""),
    ("instant", "penne_pasta2", "Penne Pasta", "pasta, penne", [("500 g", 99)], ""),
    ("sauces", "tomato_ketchup2", "Tomato Ketchup", "ketchup, tomato sauce, sauce", [("500 g", 110)], ""),
    ("sauces", "mango_pickle2", "Mango Pickle", "pickle, mango pickle, uppinakayi, ಉಪ್ಪಿನಕಾಯಿ, mavinakayi", [("300 g", 115)], ""),
    ("dry-fruits", "cashew2", "Cashews", "cashew, godambi, ಗೋಡಂಬಿ, kaju", [("100 g", 115)], ""),
    ("dry-fruits", "almond2", "Almonds", "almond, badam, ಬಾದಾಮಿ", [("100 g", 99)], ""),
    ("drinks", "cola2", "Cola", "cola, soft drink, cold drink", [("750 ml", 40)], ""),
    ("drinks", "mixed_fruit_juice2", "Mixed Fruit Juice", "juice, mixed fruit juice", [("1 L", 115)], ""),
    ("baby", "diaper_pants2", "Diaper Pants Medium", "diapers, diaper pants", [("20 pcs", 349)], ""),
    ("baby", "baby_wipes2", "Baby Wipes", "wipes, baby wipes", [("72 pcs", 149)], ""),
    ("personal", "bathing_soap2", "Bathing Soap", "soap, bath soap, sabbu, ಸಾಬೂನು", [("4 x 100 g", 99)], ""),
    ("personal", "toothpaste2", "Toothpaste", "toothpaste, paste", [("150 g", 95)], ""),
    ("personal", "shampoo2", "Shampoo", "shampoo", [("180 ml", 165)], ""),
    ("cleaning", "detergent_powder2", "Detergent Powder", "detergent, washing powder, powder", [("1 kg", 115)], ""),
    ("cleaning", "dishwash_liquid2", "Dishwash Liquid", "dishwash liquid, vessel liquid", [("500 ml", 99)], ""),
    ("kitchen", "aluminium_foil2", "Aluminium Foil", "aluminium foil, foil", [("9 m", 99)], ""),
    ("pooja", "agarbatti2", "Sandal Agarbatti", "agarbatti, incense sticks, oodubatti, ಊದುಬತ್ತಿ", [("120 sticks", 75)], ""),
    ("pet", "dog_food2", "Adult Dog Food Chicken", "dog food, pet food", [("1.2 kg", 349)], "nv"),
]  # fmt: skip


def _family_brands(index: int, count: int) -> list[str]:
    """count distinct brands for family `index`, spread out so neighbouring families do not
    always draw the same slice."""
    n = len(BRAND_NAMES)
    start = (index * 7) % n
    return [BRAND_NAMES[(start + i) % n] for i in range(count)]


def _price_factor(key: str) -> float:
    """A deterministic 0.85x to 1.25x, so brands of the same family are not all the same price."""
    digest = int(hashlib.sha256(key.encode()).hexdigest(), 16)
    return 0.85 + (digest % 41) / 100


def _multi_brand_rows() -> dict[str, str]:
    """One row per (family, brand), grouped by category, in the same `slug | Name | Brand |
    keywords | pack:price` text format the hand-written TABLE rows use."""
    by_category: dict[str, list[str]] = {}
    for index, (category, slug, name, keywords, packs, flags) in enumerate(FAMILIES):
        for brand in _family_brands(index, FAMILY_BRANDS):
            key = f"mb_{slug}_{_slug(brand)}"
            factor = _price_factor(key)
            priced = "; ".join(f"{pack}:{max(1, round(price * factor))}" for pack, price in packs)
            row = f"{key} | {brand} {name} | {brand} | {keywords} | {priced}"
            if flags:
                row += f" | {flags}"
            by_category.setdefault(category, []).append(row)
    return {category: "\n".join(rows) for category, rows in by_category.items()}


def _slug(text: str) -> str:
    return re.sub(r"[^a-z0-9]", "", text.lower().replace(".", "p"))


def _discount(key: str) -> int:
    return DISCOUNTS[int(hashlib.sha256(key.encode()).hexdigest(), 16) % len(DISCOUNTS)]


def _product(category: str, row: str) -> dict:
    cells = [c.strip() for c in row.split("|")]
    slug, name, brand, keywords, packs = cells[:5]
    flags = cells[5].split() if len(cells) > 5 else []
    max_qty = DEFAULT_MAX.get(category, 6)
    oos: set[int] = set()
    for flag in flags:
        if flag == "oos":
            oos = set(range(1, 10))
        elif flag.startswith("oos"):
            oos.add(int(flag[3:]))
        elif flag.startswith("max"):
            max_qty = int(flag[3:])
        elif flag not in ("nv", "sponsored"):
            raise ValueError(f"unknown flag {flag!r} in {slug}")
    variations = []
    for n, chunk in enumerate(packs.split(";"), start=1):
        pack, price = (part.strip() for part in chunk.rsplit(":", 1))
        sku = f"{slug}_{_slug(pack)}"
        price_paise = int(price) * 100
        off = _discount(sku)
        mrp_paise = math.ceil(int(price) * 100 / (100 - off)) * 100 if off else price_paise
        variations.append(
            {
                "sku_id": f"sku_{sku}",
                "spin_id": f"spin_{sku}",
                "pack": pack,
                "mrp_paise": mrp_paise,
                "price_paise": price_paise,
                "max_qty": max_qty,
                "veg": "nv" not in flags,
                "in_stock": n not in oos,
            }
        )
    product = {
        "product_id": f"p_{slug}",
        "name": name,
        "brand": brand,
        "category": category,
        "keywords": [k.strip() for k in keywords.split(",") if k.strip()],
        "variations": variations,
    }
    if "sponsored" in flags:
        product["sponsored"] = True
    return product


def build() -> list[dict]:
    current = json.loads(OUT.read_text(encoding="utf-8"))
    original = {p["product_id"]: p for p in current if p["product_id"] in ORIGINAL_AISLE}
    missing = set(ORIGINAL_AISLE) - set(original)
    if missing:
        raise SystemExit(f"original products missing from catalogue.json: {sorted(missing)}")
    products = []
    for product_id, category in ORIGINAL_AISLE.items():
        product = {**original[product_id], "category": category}
        extra = ORIGINAL_KEYWORD_ADD.get(product_id)
        if extra:
            product["keywords"] = [
                *product["keywords"],
                *(k for k in extra if k not in product["keywords"]),
            ]
        products.append(product)
    for category, rows in TABLE.items():
        if category not in CATEGORY_KEYS:
            raise SystemExit(f"unknown aisle {category!r}")
        products += [_product(category, r) for r in rows.strip().splitlines() if r.strip()]
    for category, rows in _multi_brand_rows().items():
        if category not in CATEGORY_KEYS:
            raise SystemExit(f"unknown aisle {category!r}")
        products += [_product(category, r) for r in rows.splitlines() if r.strip()]
    ids = [p["product_id"] for p in products]
    skus = [v["sku_id"] for p in products for v in p["variations"]]
    if len(set(ids)) != len(ids) or len(set(skus)) != len(skus):
        raise SystemExit("duplicate product or sku ids")
    return products


def dump(products: list[dict]) -> str:
    """One product per block, one variation per line: readable diffs."""
    blocks = []
    for p in products:
        head = {k: v for k, v in p.items() if k != "variations"}
        inner = ",\n".join(f"      {json.dumps(v, ensure_ascii=False)}" for v in p["variations"])
        body = ",\n".join(
            f"    {json.dumps(k)}: {json.dumps(v, ensure_ascii=False)}" for k, v in head.items()
        )
        blocks.append(f'  {{\n{body},\n    "variations": [\n{inner}\n    ]\n  }}')
    return "[\n" + ",\n".join(blocks) + "\n]\n"


if __name__ == "__main__":
    items = build()
    OUT.write_text(dump(items), encoding="utf-8", newline="\n")
    print(f"wrote {len(items)} products, {sum(len(p['variations']) for p in items)} packs")
