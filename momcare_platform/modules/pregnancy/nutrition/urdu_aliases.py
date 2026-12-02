"""Urdu / roman-Urdu food words -> the English a food database understands.

Mothers search the way they speak: "daal chawal", "anda", "murgh", "doodh".
FatSecret and USDA FoodData Central only know English, so a query is
translated word by word before it reaches them (``to_english``). The local
tables (the dish table and the USDA SR28 subset) already carry these words as
search phrases; they are asked with her words first, then the translation.

This map holds **no numbers** -- only words -- and is reviewed by hand: one
everyday roman-Urdu spelling per line, with common spelling variants. Words
not in it pass through unchanged, so English queries are untouched. Phrases
(several words) are replaced before single words, longest first.
"""

from __future__ import annotations

import re

# Several words that mean one thing (checked before single words).
PHRASES: dict[str, str] = {
    "bakra gosht": "mutton",
    "bari gosht": "beef",
    "bara gosht": "beef",
    "chota gosht": "mutton",
    "band gobi": "cabbage",
    "band gobhi": "cabbage",
    "patta gobi": "cabbage",
    "phool gobi": "cauliflower",
    "shimla mirch": "bell pepper",
    "hari mirch": "green chili",
    "lal mirch": "red chili",
    "shakar kandi": "sweet potato",
    "desi ghee": "ghee",
    "double roti": "white bread",
    "kala chana": "black chickpeas",
    "kale chane": "black chickpeas",
    "lal lobia": "kidney beans",
}

WORDS: dict[str, str] = {
    # Grains and breads
    "chawal": "rice",
    "chawul": "rice",
    "roti": "chapati",
    "chapati": "chapati",
    "chapatti": "chapati",
    "phulka": "chapati",
    "paratha": "paratha",
    "parantha": "paratha",
    "parontha": "paratha",
    "atta": "whole wheat flour",
    "maida": "white flour",
    "suji": "semolina",
    "sooji": "semolina",
    "besan": "chickpea flour",
    "makai": "corn",
    "makki": "corn",
    "bhutta": "corn",
    "daliya": "bulgur",
    "dalia": "bulgur",
    "seviyan": "vermicelli",
    "sewaiyan": "vermicelli",
    # Pulses
    "dal": "lentils",
    "daal": "lentils",
    "dhal": "lentils",
    "masoor": "lentils",
    "moong": "mung beans",
    "mung": "mung beans",
    "mash": "black gram",
    "maash": "black gram",
    "urad": "black gram",
    "chana": "chickpeas",
    "chanay": "chickpeas",
    "chane": "chickpeas",
    "cholay": "chickpeas",
    "chole": "chickpeas",
    "lobia": "black eyed peas",
    "rajma": "kidney beans",
    # Milk and eggs
    "doodh": "milk",
    "dudh": "milk",
    "dahi": "yogurt",
    "makhan": "butter",
    "malai": "cream",
    "anda": "egg",
    "anday": "egg",
    "ande": "egg",
    "andey": "egg",
    # Meat and fish
    "murgh": "chicken",
    "murghi": "chicken",
    "gosht": "meat",
    "keema": "ground beef",
    "qeema": "ground beef",
    "kaleji": "liver",
    "machli": "fish",
    "machhli": "fish",
    "machi": "fish",
    "jhinga": "shrimp",
    # Vegetables
    "sabzi": "vegetables",
    "sabji": "vegetables",
    "aloo": "potato",
    "aaloo": "potato",
    "alu": "potato",
    "palak": "spinach",
    "saag": "mustard greens",
    "sarson": "mustard greens",
    "methi": "fenugreek leaves",
    "gobi": "cauliflower",
    "gobhi": "cauliflower",
    "bhindi": "okra",
    "baingan": "eggplant",
    "bengan": "eggplant",
    "matar": "peas",
    "mattar": "peas",
    "gajar": "carrot",
    "mooli": "radish",
    "shalgam": "turnip",
    "kheera": "cucumber",
    "kaddu": "pumpkin",
    "lauki": "bottle gourd",
    "ghiya": "bottle gourd",
    "tinda": "round gourd",
    "karela": "bitter gourd",
    "arvi": "taro",
    "arbi": "taro",
    "tamatar": "tomato",
    "pyaz": "onion",
    "piyaz": "onion",
    "lehsan": "garlic",
    "adrak": "ginger",
    "podina": "mint",
    "pudina": "mint",
    "dhania": "coriander",
    # Fruit and nuts
    "kela": "banana",
    "seb": "apple",
    "aam": "mango",
    "amrood": "guava",
    "anar": "pomegranate",
    "angoor": "grapes",
    "malta": "orange",
    "kinnow": "orange",
    "tarbooz": "watermelon",
    "papita": "papaya",
    "khajoor": "dates",
    "khajur": "dates",
    "khubani": "apricot",
    "kishmish": "raisins",
    "badam": "almonds",
    "akhrot": "walnuts",
    "pista": "pistachio",
    "moongphali": "peanuts",
    "mungphali": "peanuts",
    # Other
    "cheeni": "sugar",
    "shakar": "sugar",
    "gur": "jaggery",
    "shehad": "honey",
    "namak": "salt",
    "chai": "tea",
    "lassi": "lassi",
    "tel": "oil",
}

# Connecting words with no food meaning ("aloo ka paratha" -> "potato paratha").
DROP = frozenset({"ka", "ki", "ke", "kay", "aur", "wala", "wali", "walay", "with"})


def _words(text: str) -> list[str]:
    return [w for w in re.split(r"[^a-z0-9]+", text.lower()) if w]


def to_english(query: str) -> str:
    """Her query with every known Urdu word or phrase in English.

    Unknown words are kept as typed; an all-English query comes back unchanged
    (lower-cased, punctuation as spaces)."""
    words = [w for w in _words(query) if w not in DROP] or _words(query)
    out: list[str] = []
    i = 0
    while i < len(words):
        pair = " ".join(words[i : i + 2])
        if len(words) - i >= 2 and pair in PHRASES:
            out.append(PHRASES[pair])
            i += 2
            continue
        out.append(WORDS.get(words[i], words[i]))
        i += 1
    # "chapati chapati" from "roti chapati": say each English word once.
    seen: list[str] = []
    for term in out:
        if term not in seen:
            seen.append(term)
    return " ".join(seen)
