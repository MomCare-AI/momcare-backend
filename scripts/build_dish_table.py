"""Build ``modules/pregnancy/nutrition/dish_table.py`` from the INDB (nutrition addendum).

The South Asian dish search is a curated subset of the **Indian Nutrient
Databank (INDB)**, recipe file ``INDB.xlsx``: 1,014 cooked recipes with values
per 100 g and per serving, computed by the authors from ICMR-NIN IFCT 2017
(gaps: NVIF 2004, UK CoFID 2021, USDA FDC) with USDA retention factors.

    Vijayakumar A, Dubasi HB, Awasthi A, Jaacks LM. Development of an Indian
    Food Composition Database. Current Developments in Nutrition 2024;8(7):103790.
    Data: https://github.com/lindsayjaacks/Indian-Nutrient-Databank-INDB-
    (file INDB.xlsx, branch main; downloaded 2 Dec 2026).

Every nutrient value in the generated module is copied from that file by this
script -- never typed by hand -- so a reviewer can re-run it and diff:

    uv run python scripts/build_dish_table.py /path/to/INDB.xlsx
    uv run ruff format momcare_platform/modules/pregnancy/nutrition/dish_table.py

Only the INDB codes in ``CURATED`` are kept. The display names and the search
phrases (biryani, daal, aloo gobi, ...) are ours; the numbers are the INDB's.
An empty INDB field stays ``None`` (unknown), never 0.

Checks (the build stops on any failure, it never drops a row silently):

- the header names the unit of every column we read (``energy_kcal``,
  ``protein_g``, ``carb_g``, ``fat_g``, ``fibre_g``, ``calcium_mg``,
  ``iron_mg``, ``sodium_mg`` and their ``unit_serving_`` twins);
- energy agrees with 4 kcal/g protein + 4 kcal/g carbohydrate + 9 kcal/g fat
  within 12 % (a kJ column read as kcal, or mg as g, cannot pass);
- per 100 g: protein + carbohydrate + fat + fibre <= 100 g, calcium <= 1500 mg,
  iron <= 40 mg, sodium <= 4000 mg;
- fat <= ``MAX_FAT_G`` per 100 g: the INDB counts all the oil a recipe
  deep-fries in as eaten (aloo pakora 677 kcal / 100 g), so deep-fried recipes
  would overstate energy and fat; they are left out (Builder's call);
- the serving weight is derived from the INDB's own per-serving and per-100 g
  values (``100 * serving / per_100g``) and must agree within 1 % across
  energy, protein, carbohydrate and fat. A serving heavier than
  ``MAX_SERVING_G`` (a whole tandoori chicken, a 1 kg "bowl" of kofta curry --
  the recipe's batch divided by its stated servings) is not kept; 100 g always is.
"""

from __future__ import annotations

import re
import sys
import zipfile
from pathlib import Path
from xml.etree import ElementTree

OUT = (
    Path(__file__).resolve().parent.parent
    / "momcare_platform"
    / "modules"
    / "pregnancy"
    / "nutrition"
    / "dish_table.py"
)

# INDB column -> our nutrient key. The unit is part of the INDB column name.
COLUMNS = {
    "energy_kcal": "energy_kcal",
    "protein_g": "protein_g",
    "carb_g": "carbohydrate_g",
    "fat_g": "fat_g",
    "fibre_g": "fibre_g",
    "calcium_mg": "calcium_mg",
    "iron_mg": "iron_mg",
    "sodium_mg": "sodium_mg",
}
ATWATER_TOLERANCE = 0.12
SERVING_TOLERANCE = 0.01
MAX_FAT_G = 35.0
MAX_SERVING_G = 500.0
LIMITS_PER_100G = {"calcium_mg": 1500.0, "iron_mg": 40.0, "sodium_mg": 4000.0}

SOURCE_BOOKS = {
    "asc_manual": "The Art & Science of Cooking, 5th ed. (2007)",
    "bfp_manual": "Basic Food Preparation, 4th ed. (2011)",
    "open_source_recipes": "an open online recipe listed in the INDB's recipe_links.xlsx",
}

# Looked at and left out by the checks below (2 Dec 2026), so not listed:
# deep-fried, fat > MAX_FAT_G per 100 g -- ASC168 kadhi with pakodi, ASC214 dum
# aloo, ASC205 lauki kofta curry, ASC237 shami kebab, ASC243 chicken kebab,
# ASC236 mutton chops, ASC279 dahi bhalla, BFP430 minced-meat cutlet, ASC277
# boondi raita (and every pakora, samosa, puri, kachori, gulab jamun: 40-83 g fat
# per 100 g); energy disagrees with 4P+4C+9F by > 12 % -- BFP141 mutton pulao,
# BFP142 chicken pulao. The INDB has no haleem, nihari, paya, karahi, chicken
# biryani or jalebi recipe.
# (INDB code, display name, search phrases, nearest-recipe phrases)
# Search phrases are what she types (roman Urdu and English, spelling variants
# included). "Nearest" phrases name a dish the INDB does not have, served by the
# closest recipe it does have; the result then says so. Kept short on purpose.
CURATED: list[tuple[str, str, tuple[str, ...], tuple[str, ...]]] = [
    # Rice
    ("ASC122", "Mutton biryani", ("biryani", "biriyani", "mutton biryani", "gosht biryani"),
     ("chicken biryani", "murgh biryani", "beef biryani")),
    ("ASC123", "Vegetable biryani", ("vegetable biryani", "veg biryani", "sabzi biryani", "biryani"), ()),
    ("ASC113", "Boiled rice (chawal)", ("chawal", "boiled rice", "plain rice", "sada chawal", "uble chawal"), ()),
    ("ASC114", "Plain pulao", ("pulao", "pulaw", "palao", "plain pulao"),
     ("chicken pulao", "murgh pulao", "mutton pulao", "gosht pulao", "yakhni pulao", "beef pulao")),
    ("ASC115", "Vegetable pulao", ("vegetable pulao", "sabzi pulao", "pulao"), ()),
    ("BFP136", "Matar pulao (peas)", ("matar pulao", "peas pulao", "mattar pulao"), ()),
    ("BFP134", "Zeera rice / pulao", ("zeera rice", "jeera rice", "zeera pulao", "jeera pulao"), ()),
    ("BFP144", "Khichdi", ("khichdi", "khichri", "khichari", "khitchdi"), ()),
    ("ASC125", "Meethe chawal (sweet rice)", ("meethe chawal", "meetha chawal", "sweet rice"), ("zarda",)),
    # Breads
    ("ASC096", "Roti / chapati", ("roti", "chapati", "chapatti", "phulka", "chapati roti"), ()),
    ("ASC097", "Paratha, plain", ("paratha", "parantha", "parontha", "plain paratha"), ()),
    ("ASC098", "Aloo paratha", ("aloo paratha", "aloo ka paratha", "potato paratha"), ()),
    ("ASC099", "Mooli paratha", ("mooli paratha", "mooli ka paratha", "radish paratha"), ()),
    ("ASC100", "Gobi paratha", ("gobi paratha", "gobhi paratha", "cauliflower paratha"), ()),
    ("ASC101", "Daal paratha", ("dal paratha", "daal paratha"), ()),
    ("ASC104", "Keema paratha", ("keema paratha", "qeema paratha", "kheema paratha"), ()),
    ("BFP110", "Methi paratha", ("methi paratha",), ()),
    ("ASC142", "Naan", ("naan", "nan", "plain naan"), ()),
    ("ASC150", "Makki ki roti", ("makki ki roti", "makki roti", "makai roti", "corn roti"), ()),
    # Daal and pulses
    ("ASC151", "Moong daal (dhuli)", ("moong dal", "moong daal", "moong ki dal", "dal", "daal", "dhal"), ()),
    ("ASC155", "Mixed daal", ("mixed dal", "mix dal", "mixed daal", "dal", "daal"), ()),
    ("ASC157", "Masoor daal (sabut)", ("masoor", "masoor dal", "masoor daal", "masoor ki dal", "sabut masoor"), ()),
    ("ASC152", "Mash daal (dhuli urad)", ("mash dal", "mash daal", "maash", "mash ki dal", "urad dal"), ()),
    ("ASC159", "Sabut mash (whole urad)", ("sabut mash", "whole urad", "sabut urad"), ()),
    ("ASC156", "Sabut moong (whole)", ("sabut moong", "whole moong"), ()),
    ("OSR142", "Chana daal", ("chana dal", "chana daal", "chane ki dal", "channa dal"), ()),
    ("ASC153", "Chana daal with lauki", ("lauki chana dal", "chana dal lauki", "ghiya chana dal", "lauki dal"), ()),
    ("BFP172", "Daal palak (arhar with spinach)", ("dal palak", "daal palak", "palak dal", "palak daal"), ()),
    ("BFP170", "Khatti daal", ("khatti dal", "khatti daal"), ()),
    ("OSR139", "Daal makhani", ("dal makhani", "daal makhani"), ()),
    ("OSR155", "Maa chanay ki daal", ("maa chane ki dal", "maa chanay ki daal", "mash chana dal"), ()),
    ("ASC162", "Chana (white chickpea) curry", ("chana", "chanay", "chane", "cholay", "chole", "safed chane",
                                                 "chana curry", "chickpea curry", "chana salan"), ()),
    ("BFP185", "Kabuli chana masala", ("kabuli chana", "chana masala", "cholay masala", "chole masala"), ()),
    ("ASC161", "Kale chane (black chickpea) curry", ("kale chane", "kala chana", "black chana", "kalay chanay"), ()),
    ("ASC163", "Lobia curry", ("lobia", "lobia curry", "lobia salan"), ()),
    ("ASC165", "Rajma curry", ("rajma", "rajmah", "lal lobia", "kidney bean curry"), ()),
    # Vegetables (sabzi)
    ("ASC171", "Aloo gobi", ("aloo gobi", "aloo gobhi", "gobi aloo", "potato cauliflower"), ()),
    ("BFP276", "Aloo gobi matar", ("aloo gobi matar", "gobi matar", "gobi matar aloo"), ()),
    ("ASC190", "Aloo matar", ("aloo matar", "matar aloo", "aloo mattar"), ()),
    ("BFP239", "Aloo ki sabzi / salan", ("aloo ki sabzi", "aloo salan", "aloo curry", "aloo ka salan", "potato curry"), ()),
    ("ASC178", "Sookhe aloo (aloo bhujia)", ("sookhe aloo", "aloo bhujia", "aloo fry", "dry aloo"), ()),
    ("ASC175", "Aloo methi", ("aloo methi", "methi aloo"), ()),
    ("BFP257", "Aloo palak", ("aloo palak", "palak aloo"), ()),
    ("ASC172", "Aloo shimla mirch", ("aloo shimla mirch", "shimla mirch aloo", "aloo capsicum"), ()),
    ("ASC217", "Sarson ka saag", ("saag", "sarson ka saag", "sarson saag", "sag"), ()),
    ("ASC215", "Palak paneer", ("palak paneer", "saag paneer"), ()),
    ("ASC191", "Matar paneer", ("matar paneer", "mattar paneer"), ()),
    ("ASC226", "Karahi paneer", ("karahi paneer", "kadhai paneer", "kadai paneer"), ()),
    ("ASC221", "Shahi paneer", ("shahi paneer",), ()),
    ("ASC193", "Matar ki sabzi (peas curry)", ("matar ki sabzi", "peas curry"), ()),
    ("ASC173", "Band gobi matar (cabbage and peas)", ("band gobi", "band gobhi", "patta gobi", "cabbage peas",
                                                       "band gobi matar"), ()),
    ("ASC174", "Gajar methi", ("gajar methi",), ()),
    ("ASC177", "Baingan ka bharta", ("baingan bharta", "baingan ka bharta", "bharta", "bhurta"), ()),
    ("BFP269", "Bhindi (okra) sabzi", ("bhindi", "bhindi masala", "bhindi ki sabzi", "bhindi fry"), ()),
    ("ASC184", "Bharwa bhindi (stuffed okra)", ("bharwa bhindi", "stuffed bhindi"), ()),
    ("ASC185", "Bharwa tinday (stuffed round gourd)", ("tinda", "tinday", "tinde", "bharwa tinde"), ()),
    ("BFP273", "Bharwa karela (stuffed bitter gourd)", ("karela", "karelay", "karele", "bharwa karela"), ()),
    ("BFP263", "Arvi (sookhi)", ("arvi", "arbi", "arvi ki sabzi"), ()),
    ("BFP277", "Vegetable jalfrezi", ("jalfrezi", "vegetable jalfrezi", "sabzi jalfrezi"), ()),
    # Meat, chicken, fish, eggs
    ("ASC240", "Chicken curry (salan)", ("chicken curry", "chicken salan", "murgh salan", "murghi ka salan",
                                         "murgh curry"), ()),
    ("OSR066", "Handi chicken", ("handi chicken", "chicken handi", "murgh handi"),
     ("chicken karahi", "karahi chicken", "murgh karahi", "karahi")),
    ("BFP222", "Chicken korma", ("chicken korma", "chicken qorma", "murgh korma", "korma", "qorma"), ()),
    ("BFP194", "Mutton korma", ("mutton korma", "mutton qorma", "gosht korma", "korma", "qorma"), ("beef korma",)),
    ("ASC227", "Rogan josh", ("rogan josh", "roghan josh"), ()),
    ("ASC234", "Mutton do pyaza", ("do pyaza", "do piaza", "gosht do pyaza", "mutton do pyaza"), ()),
    ("ASC228", "Palak gosht", ("palak gosht", "saag gosht", "palak mutton"), ()),
    ("ASC229", "Keema matar", ("keema", "qeema", "kheema", "keema matar", "qeema matar", "matar keema"), ()),
    ("BFP197", "Kofta curry (meatballs)", ("kofta", "kofte", "koftay", "kofta curry", "kofta salan",
                                           "meatball curry"), ()),
    ("BFP201", "Nargisi kofta", ("nargisi kofta",), ()),
    ("BFP199", "Seekh kebab (mutton)", ("seekh kebab", "seekh kabab", "sheekh kabab", "seekh"), ("chicken seekh kebab",)),
    ("BFP198", "Boti kebab", ("boti", "boti kebab", "boti kabab"), ()),
    ("ASC241", "Tandoori chicken", ("tandoori chicken", "chicken tandoori"), ()),
    ("OSR062", "Afghani chicken", ("afghani chicken",), ()),
    ("BFP090", "Chicken stew", ("chicken stew", "murgh stew"), ()),
    ("ASC246", "Fish curry (machli ka salan)", ("fish curry", "machli curry", "machli ka salan", "fish salan",
                                                 "machhli salan"), ()),
    ("BFP240", "Anda curry (egg curry)", ("anda curry", "egg curry", "anday ka salan", "anda salan",
                                          "ande ka salan"), ()),
    ("ASC061", "Omelette, plain", ("omelette", "omelet", "anda omelette", "egg omelette", "amlet"), ()),
    ("ASC059", "Anda bhurji (scrambled egg)", ("anda bhurji", "egg bhurji", "bhurji", "scrambled egg",
                                               "ande ki bhurji"), ()),
    # Snacks
    ("ASC170", "Moong chaat (sprouted)", ("moong chaat", "sprouts chaat"), ()),
    # Raita, lassi, tea
    ("ASC273", "Kheera raita (cucumber)", ("raita", "kheera raita", "cucumber raita"), ()),
    ("ASC269", "Tamatar pyaz raita", ("raita", "tamatar raita", "kachumber raita", "tomato onion raita"), ()),
    ("ASC275", "Podina raita (mint)", ("podina raita", "pudina raita", "mint raita"), ()),
    ("OSR090", "Pyaz raita (onion)", ("pyaz raita", "onion raita"), ()),
    ("ASC021", "Lassi, sweet", ("lassi", "meethi lassi", "sweet lassi"), ()),
    ("ASC022", "Lassi, salted", ("lassi", "namkeen lassi", "salted lassi"), ()),
    ("ASC001", "Chai (tea with milk)", ("chai", "garam chai", "tea", "doodh wali chai"), ()),
    ("BFP007", "Kehwa (Kashmiri tea)", ("kehwa", "qehwa", "kahwa", "kashmiri tea"), ()),
    ("ASC016", "Banana milkshake", ("banana milkshake", "kela milkshake", "banana shake"), ()),
    ("ASC017", "Mango milkshake", ("mango milkshake", "aam milkshake", "mango shake"), ()),
    ("ASC047", "Meetha daliya (cracked wheat porridge)", ("daliya", "dalia", "meetha daliya"), ()),
    # Sweets
    ("ASC282", "Kheer (rice)", ("kheer", "chawal ki kheer", "rice kheer"), ()),
    ("ASC285", "Seviyan kheer (vermicelli)", ("seviyan", "sewaiyan", "sevaiyan", "vermicelli kheer"),
     ("sheer khurma",)),
    ("ASC292", "Phirni", ("phirni", "firni"), ()),
    ("ASC293", "Suji ka halwa", ("suji halwa", "suji ka halwa", "sooji halwa", "halwa"), ()),
    ("ASC295", "Gajar ka halwa", ("gajar halwa", "gajar ka halwa", "halwa"), ()),
    ("ASC299", "Moong daal halwa", ("moong dal halwa", "moong daal halwa"), ()),
    ("ASC296", "Anday ka halwa", ("anday ka halwa", "egg halwa", "ande ka halwa"), ()),
    ("OSR025", "Rabri", ("rabri", "rabdi"), ()),
    ("ASC321", "Kulfi", ("kulfi",), ()),
    ("ASC302", "Custard", ("custard",), ()),
    ("ASC335", "Barfi", ("barfi", "burfi"), ()),
    ("ASC343", "Besan ladoo", ("ladoo", "laddu", "besan ladoo", "besan laddu"), ()),
]  # fmt: skip

_NS = "{http://schemas.openxmlformats.org/spreadsheetml/2006/main}"


def _column_index(ref: str) -> int:
    letters = re.match(r"[A-Z]+", ref)
    if letters is None:
        raise ValueError(f"bad cell reference {ref!r}")
    n = 0
    for ch in letters.group():
        n = n * 26 + ord(ch) - 64
    return n - 1


def read_xlsx(path: Path) -> list[list[str | None]]:
    """The first sheet's rows, standard library only (an .xlsx is zipped XML)."""
    with zipfile.ZipFile(path) as book:
        shared: list[str] = []
        if "xl/sharedStrings.xml" in book.namelist():
            for item in ElementTree.fromstring(book.read("xl/sharedStrings.xml")).iter(f"{_NS}si"):
                shared.append("".join(t.text or "" for t in item.iter(f"{_NS}t")))
        sheet = ElementTree.fromstring(book.read("xl/worksheets/sheet1.xml"))
    rows: list[list[str | None]] = []
    for row in sheet.iter(f"{_NS}row"):
        cells: dict[int, str | None] = {}
        for cell in row.iter(f"{_NS}c"):
            value = cell.find(f"{_NS}v")
            text = value.text if value is not None else None
            if text is not None and cell.get("t") == "s":
                text = shared[int(text)]
            cells[_column_index(cell.get("r", "A1"))] = text
        rows.append([cells.get(i) for i in range(max(cells) + 1)] if cells else [])
    return rows


def _number(text: str | None) -> float | None:
    if text is None or str(text).strip() in ("", "NA", "N"):
        return None
    return float(text)


def _round(value: float | None) -> float | None:
    return round(value, 2) if value is not None else None


def _check(code: str, per_100g: dict) -> list[str]:
    problems = []
    p, c, f, fib = (per_100g[k] or 0.0 for k in ("protein_g", "carbohydrate_g", "fat_g", "fibre_g"))
    energy = per_100g["energy_kcal"]
    if energy is None or energy <= 0:
        problems.append("no energy value")
    else:
        atwater = 4 * p + 4 * c + 9 * f
        if abs(energy - atwater) / energy > ATWATER_TOLERANCE:
            problems.append(f"energy {energy:.0f} kcal vs 4P+4C+9F {atwater:.0f} kcal")
    if p + c + f + fib > 100:
        problems.append(f"macronutrients add to {p + c + f + fib:.1f} g per 100 g")
    for key, limit in LIMITS_PER_100G.items():
        if (per_100g[key] or 0) > limit:
            problems.append(f"{key} {per_100g[key]} over {limit}")
    if f > MAX_FAT_G:
        problems.append(f"fat {f:.1f} g / 100 g: a deep-fried recipe counting all its frying oil")
    return [f"{code}: {p}" for p in problems]


def build(path: Path) -> str:
    rows = read_xlsx(path)
    header = [str(h) for h in rows[0]]
    index = {name: i for i, name in enumerate(header)}
    missing = [c for c in [*COLUMNS, *(f"unit_serving_{c}" for c in COLUMNS), "servings_unit"] if c not in index]
    if missing:
        sys.exit(f"INDB.xlsx: columns not found (unit check): {missing}")
    by_code = {str(r[0]).strip(): r for r in rows[1:] if r}

    def cell(row, name):
        i = index[name]
        return _number(row[i]) if i < len(row) else None

    problems: list[str] = []
    dishes = []
    seen = set()
    for code, name, phrases, nearest in CURATED:
        if code in seen:
            problems.append(f"{code}: listed twice")
        seen.add(code)
        row = by_code.get(code)
        if row is None:
            problems.append(f"{code}: not in INDB.xlsx")
            continue
        per_100g = {ours: _number(row[index[theirs]]) for theirs, ours in COLUMNS.items()}
        problems += _check(code, per_100g)
        servings = [{"serving_id": "100g", "description": "100 g", "grams": 100.0}]
        unit = (row[index["servings_unit"]] or "").strip() if index["servings_unit"] < len(row) else ""
        weights = []
        for theirs in ("energy_kcal", "protein_g", "carb_g", "fat_g"):
            base, serving = cell(row, theirs), cell(row, f"unit_serving_{theirs}")
            if base and serving is not None:
                weights.append(100.0 * serving / base)
        if unit and weights:
            if max(weights) - min(weights) > SERVING_TOLERANCE * max(weights):
                problems.append(f"{code}: serving weights disagree {weights}")
            grams = round(sum(weights) / len(weights))
            if 0 < grams <= MAX_SERVING_G:
                servings.append({"serving_id": "s1", "description": f"1 {unit} ({grams} g)", "grams": float(grams)})
        dishes.append(
            {
                "code": code,
                "indb_name": str(row[1]).strip(),
                "source_book": SOURCE_BOOKS.get(str(row[2]).strip(), str(row[2]).strip()),
                "name": name,
                "phrases": list(phrases),
                "nearest": list(nearest),
                "per_100g": {k: _round(v) for k, v in per_100g.items()},
                "servings": servings,
            }
        )
    if problems:
        sys.exit("INDB checks failed:\n  " + "\n  ".join(problems))

    out = [
        '"""South Asian dish composition table -- GENERATED, do not edit by hand.',
        "",
        "Source: Indian Nutrient Databank (INDB), recipe file INDB.xlsx -- Vijayakumar A,",
        "Dubasi HB, Awasthi A, Jaacks LM. Development of an Indian Food Composition",
        "Database. Current Developments in Nutrition 2024;8(7):103790. Data:",
        "github.com/lindsayjaacks/Indian-Nutrient-Databank-INDB- (downloaded 2 Dec 2026).",
        "Values are per 100 g of the cooked recipe; ``None`` = empty in the INDB (unknown,",
        "never 0). The serving (``s1``) is the INDB's own serving, its weight derived",
        "from the INDB's per-serving and per-100 g values. Display names and search",
        "phrases are MomCare's. Regenerate with ``scripts/build_dish_table.py``.",
        '"""',
        "",
        "SOURCE = (",
        '    "Indian Nutrient Databank (INDB), Vijayakumar et al., Curr Dev Nutr 2024;8(7):103790; "',
        '    "recipe values per 100 g cooked dish"',
        ")",
        'SOURCE_VERSION = "INDB 2024 (INDB.xlsx)"',
        "",
        "DISHES: tuple[dict, ...] = (",
    ]
    for dish in dishes:
        out.append("    {")
        for key, value in dish.items():
            out.append(f"        {key!r}: {value!r},")
        out.append("    },")
    out.append(")")
    return "\n".join(out) + "\n"


def main() -> None:
    if len(sys.argv) != 2:
        sys.exit("usage: build_dish_table.py /path/to/INDB.xlsx")
    OUT.write_text(build(Path(sys.argv[1])), encoding="utf-8")
    print(f"wrote {OUT} ({len(CURATED)} dishes)")


if __name__ == "__main__":
    main()
