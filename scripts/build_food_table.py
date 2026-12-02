"""Build ``modules/pregnancy/nutrition/food_table.py`` from USDA SR28 (Phase 14).

The local food search (used whenever no FatSecret key is configured) is a
curated subset of the **USDA National Nutrient Database for Standard
Reference, Release 28** (September 2015, revised May 2016), abbreviated file
``ABBREV.txt`` (field layout: SR28 documentation, "Abbreviated file", p. 44).
Every nutrient value in the generated module is copied from that file by this
script -- never typed by hand -- so a reviewer can re-run it and diff.

Where to get ``ABBREV.txt``: the USDA ARS SR28 download ("sr28abbr.zip"), or
the npm package ``fda-nutrient-database@1.0.2`` (MIT), which ships SR28's
file under ``data/ABBREV.txt`` (that copy was used on 2 Dec 2026 -- the USDA
sites were not reachable from the build machine -- and spot-checked against
published SR28 values: lentils 16070 = 116 kcal, 9.02 g protein, 3.33 mg iron;
diffing it against the USDA download is a review item).

    uv run python scripts/build_food_table.py /path/to/ABBREV.txt
    uv run ruff format momcare_platform/modules/pregnancy/nutrition/food_table.py

Only the NDB numbers in ``CURATED`` are kept. The display names and the local
search words (``aliases``: roti, dal, palak, ...) are ours; the numbers are
USDA's. An empty SR28 field stays ``None`` (unknown), never 0.
"""

from __future__ import annotations

import sys
from pathlib import Path

OUT = (
    Path(__file__).resolve().parent.parent
    / "momcare_platform"
    / "modules"
    / "pregnancy"
    / "nutrition"
    / "food_table.py"
)

# ABBREV.txt column index -> our nutrient key (units per 100 g edible portion).
COLUMNS = {
    3: "energy_kcal",
    4: "protein_g",
    5: "fat_g",
    7: "carbohydrate_g",
    8: "fibre_g",
    10: "calcium_mg",
    11: "iron_mg",
    15: "sodium_mg",
}
GMWT_1, GMWT_DESC_1, GMWT_2, GMWT_DESC_2 = 48, 49, 50, 51

# (our code, NDB number, display name, local search words)
CURATED: list[tuple[str, str, str, tuple[str, ...]]] = [
    # Breads and grains
    ("roti_plain", "28306", "Chapati / roti, plain", ("roti", "chapati", "phulka")),
    ("roti_whole_wheat", "28285", "Chapati / roti, whole wheat", ("roti", "chapati", "atta roti")),
    ("paratha_whole_wheat", "28286", "Paratha, whole wheat", ("paratha", "parontha")),
    ("naan_plain", "28307", "Naan, plain", ("naan", "nan")),
    ("bread_white", "18069", "White bread", ("bread", "double roti", "toast")),
    ("rice_white_cooked", "20045", "White rice, cooked", ("rice", "chawal", "boiled rice")),
    ("rice_brown_cooked", "20037", "Brown rice, cooked", ("rice", "brown rice")),
    ("oats_cooked", "08121", "Oats porridge, cooked with water", ("oats", "porridge", "oatmeal")),
    ("semolina", "20066", "Semolina (suji), enriched, dry", ("suji", "sooji", "semolina")),
    ("corn_sweet_cooked", "11168", "Sweet corn, cooked", ("corn", "makai", "bhutta")),
    # Pulses
    ("lentils_cooked", "16070", "Lentils (masoor dal), cooked", ("dal", "daal", "masoor", "lentils")),
    ("chickpeas_cooked", "16057", "Chickpeas (chana), cooked", ("chana", "chole", "chickpeas")),
    ("kidney_beans_cooked", "16033", "Red kidney beans (rajma), cooked", ("rajma", "kidney beans")),
    ("mung_beans_cooked", "16081", "Mung beans (moong), cooked", ("moong", "mung", "dal")),
    ("cowpeas_cooked", "16063", "Black-eyed peas (lobia), cooked", ("lobia", "black eyed peas", "cowpeas")),
    ("pigeon_peas_cooked", "16102", "Pigeon peas (arhar / toor), cooked", ("arhar", "toor", "dal")),
    # Milk and eggs
    ("milk_whole", "01211", "Milk, whole (cow)", ("milk", "doodh")),
    ("milk_buffalo", "01108", "Milk, buffalo", ("milk", "doodh", "buffalo milk")),
    ("yogurt_plain_whole", "01116", "Yogurt (dahi), plain, whole milk", ("dahi", "yogurt", "curd")),
    ("egg_boiled", "01129", "Egg, hard-boiled", ("egg", "anda", "boiled egg")),
    ("egg_fried", "01128", "Egg, fried", ("egg", "anda", "fried egg")),
    # Meat and fish
    ("chicken_breast_roasted", "05064", "Chicken breast, roasted", ("chicken", "murgh", "murghi")),
    ("chicken_leg_stewed", "05083", "Chicken leg, stewed", ("chicken", "murgh", "salan")),
    ("goat_roasted", "17169", "Goat meat (mutton), roasted", ("mutton", "goat", "bakra", "gosht")),
    ("beef_mince_cooked", "23573", "Beef mince (80% lean), cooked", ("keema", "qeema", "beef", "gosht")),
    ("beef_liver_braised", "13326", "Beef liver, braised", ("kaleji", "liver")),
    ("chicken_liver_simmered", "05028", "Chicken liver, simmered", ("kaleji", "liver")),
    ("fish_tilapia_cooked", "15262", "Fish (tilapia), cooked", ("fish", "machli", "machhli")),
    # Vegetables
    ("spinach_cooked", "11458", "Spinach (palak), cooked", ("palak", "spinach", "saag")),
    ("mustard_greens_cooked", "11271", "Mustard greens (sarson), cooked", ("sarson", "saag", "mustard greens")),
    ("potato_boiled", "11365", "Potato (aloo), boiled", ("aloo", "potato")),
    ("tomato_raw", "11529", "Tomato, raw", ("tamatar", "tomato")),
    ("onion_raw", "11282", "Onion, raw", ("pyaz", "piyaz", "onion")),
    ("cauliflower_cooked", "11136", "Cauliflower (gobi), cooked", ("gobi", "cauliflower")),
    ("okra_cooked", "11279", "Okra (bhindi), cooked", ("bhindi", "okra", "lady finger")),
    ("eggplant_cooked", "11210", "Eggplant (baingan), cooked", ("baingan", "brinjal", "eggplant")),
    ("peas_cooked", "11313", "Green peas (matar), cooked", ("matar", "peas")),
    ("carrot_raw", "11124", "Carrot, raw", ("gajar", "carrot")),
    ("cucumber_raw", "11205", "Cucumber, raw", ("kheera", "cucumber")),
    ("pumpkin_cooked", "11423", "Pumpkin (kaddu), cooked", ("kaddu", "pumpkin")),
    ("cabbage_cooked", "11110", "Cabbage, cooked", ("band gobi", "cabbage")),
    ("beets_cooked", "11081", "Beetroot (chukandar), cooked", ("chukandar", "beetroot", "beets")),
    # Fruit
    ("banana", "09040", "Banana", ("kela", "banana")),
    ("apple", "09003", "Apple, with skin", ("seb", "apple")),
    ("orange", "09200", "Orange", ("malta", "orange", "kinnow")),
    ("guava", "09139", "Guava", ("amrood", "guava")),
    ("mango", "09176", "Mango", ("aam", "mango")),
    ("dates_medjool", "09421", "Dates (Medjool)", ("khajoor", "khajur", "dates")),
    ("pomegranate", "09286", "Pomegranate", ("anar", "pomegranate")),
    ("watermelon", "09326", "Watermelon", ("tarbooz", "watermelon")),
    ("papaya", "09226", "Papaya", ("papita", "papaya")),
    ("apricots_dried", "09032", "Apricots, dried", ("khubani", "apricot")),
    ("raisins", "09298", "Raisins", ("kishmish", "raisins")),
    # Nuts, fats and sugar
    ("peanuts_roasted", "16390", "Peanuts, dry-roasted, unsalted", ("moongphali", "peanuts")),
    ("almonds", "12061", "Almonds", ("badam", "almonds")),
    ("walnuts", "12155", "Walnuts", ("akhrot", "walnuts")),
    ("ghee", "01003", "Ghee (butter oil, anhydrous)", ("ghee", "desi ghee")),
    ("canola_oil", "04582", "Cooking oil (canola)", ("oil", "cooking oil", "canola")),
    ("sugar", "19335", "Sugar, white", ("cheeni", "sugar")),
]


def _number(text: str) -> float | None:
    text = text.strip()
    return float(text) if text else None


def _text(field: str) -> str:
    return field.strip().strip("~").strip()


def read_abbrev(path: Path) -> dict[str, list[str]]:
    rows = {}
    for line in path.read_text(encoding="latin-1").splitlines():
        fields = line.split("^")
        rows[_text(fields[0])] = fields
    return rows


def build(path: Path) -> str:
    rows = read_abbrev(path)
    out = [
        '"""Local food composition table (Phase 14) -- GENERATED, do not edit by hand.',
        "",
        "Source: USDA National Nutrient Database for Standard Reference, Release 28",
        "(USDA ARS Nutrient Data Laboratory, September 2015, revised May 2016),",
        "abbreviated file ABBREV.txt. Values are per 100 g edible portion; ``None`` = the",
        "field is empty in SR28 (unknown, never 0). Household measures are SR28's own",
        "GmWt_1 / GmWt_2. Regenerate with ``scripts/build_food_table.py``.",
        '"""',
        "",
        "SOURCE = (",
        '    "USDA National Nutrient Database for Standard Reference, Release 28 (Sept 2015, rev. May 2016), "',
        '    "abbreviated file ABBREV.txt"',
        ")",
        'SOURCE_VERSION = "SR28"',
        "",
        "FOODS: tuple[dict, ...] = (",
    ]
    for code, ndb, name, aliases in CURATED:
        fields = rows[ndb]
        per_100g = {key: _number(fields[index]) for index, key in COLUMNS.items()}
        servings = [{"serving_id": "100g", "description": "100 g", "grams": 100.0}]
        for weight, desc, sid in ((GMWT_1, GMWT_DESC_1, "m1"), (GMWT_2, GMWT_DESC_2, "m2")):
            grams = _number(fields[weight])
            label = _text(fields[desc])
            if grams and label:
                servings.append({"serving_id": sid, "description": label, "grams": grams})
        out.append("    {")
        out.append(f'        "code": "{code}",')
        out.append(f'        "ndb_no": "{ndb}",')
        out.append(f'        "usda_description": "{_text(fields[1])}",')
        out.append(f'        "name": "{name}",')
        out.append(f'        "aliases": {list(aliases)!r},')
        out.append(f'        "per_100g": {per_100g!r},')
        out.append(f'        "servings": {servings!r},')
        out.append("    },")
    out.append(")")
    return "\n".join(out) + "\n"


def main() -> None:
    if len(sys.argv) != 2:
        sys.exit("usage: build_food_table.py /path/to/ABBREV.txt")
    OUT.write_text(build(Path(sys.argv[1])), encoding="utf-8")
    print(f"wrote {OUT.relative_to(Path.cwd()) if OUT.is_relative_to(Path.cwd()) else OUT} ({len(CURATED)} foods)")


if __name__ == "__main__":
    main()
