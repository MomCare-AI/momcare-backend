"""ISO 3166-1 countries: one code per country, and the name people read.

Framework-free and database-free (like ``regions.py``), so the region lookup
and the serializers can both use it without importing a model.

The data is the ISO 3166-1 list as packaged by ``pycountry`` (from Debian's
``iso-codes``), not a hand-typed copy: 249 countries, each with its alpha-2
code. Only the display names of a handful are adjusted, to the short names the
onboarding form already shows ("Iran", not "Iran, Islamic Republic of"), so a
hospital sees the same word before and after saving.

Why codes at all (decision D23): a free-text country is matched case-sensitively
against a list of names, so "pakistan", "Pakistan " and "PK" were three
different answers to the same question, and the risk model's region came out
None for two of them. A two-letter code has one spelling.
"""

from __future__ import annotations

from functools import cache

import pycountry

# Names the onboarding form offers that ISO spells differently or that
# ``pycountry.countries.lookup`` does not know. Everything else on the form
# resolves through the ISO name, common name or official name directly (a test
# checks every form name resolves).
_ALIASES = {
    "congo (drc)": "CD",
    "democratic republic of the congo": "CD",
    "drc": "CD",
    "palestine": "PS",
    "russia": "RU",
    "turkey": "TR",
    "uk": "GB",
    "usa": "US",
    "u.s.a.": "US",
    "uae": "AE",
}

# The short names people actually use, for the countries whose ISO name is
# long-winded. Keeps ``country`` (the display text stored beside the code) equal
# to what the form sends today.
_DISPLAY_NAMES = {
    "BO": "Bolivia",
    "CD": "Congo (DRC)",
    "CZ": "Czech Republic",
    "IR": "Iran",
    "KR": "South Korea",
    "MD": "Moldova",
    "PS": "Palestine",
    "RU": "Russia",
    "SY": "Syria",
    "TR": "Turkey",
    "TW": "Taiwan",
    "TZ": "Tanzania",
    "VE": "Venezuela",
    "VN": "Vietnam",
}


def country_name(code: str) -> str:
    """The display name for an ISO alpha-2 code ("" for an unknown code)."""
    code = (code or "").strip().upper()
    if code in _DISPLAY_NAMES:
        return _DISPLAY_NAMES[code]
    country = pycountry.countries.get(alpha_2=code) if len(code) == 2 else None
    if country is None:
        return ""
    return getattr(country, "common_name", None) or country.name


def is_country_code(code: str) -> bool:
    code = (code or "").strip()
    return len(code) == 2 and pycountry.countries.get(alpha_2=code.upper()) is not None


def country_code_for(value: str | None) -> str | None:
    """The ISO alpha-2 code for a code or a country name, or None.

    Exact matching only (case and surrounding spaces forgiven): a fuzzy match
    that picks the wrong country would put a hospital in the wrong model region,
    and that is worse than asking the user to choose again.
    """
    text = (value or "").strip()
    if not text:
        return None
    if len(text) == 2:
        return text.upper() if is_country_code(text) else None
    alias = _ALIASES.get(text.lower())
    if alias:
        return alias
    try:
        return pycountry.countries.lookup(text).alpha_2
    except LookupError:
        return None


@cache
def all_countries() -> tuple[tuple[str, str], ...]:
    """Every ISO 3166-1 country as (code, display name), sorted by name."""
    rows = [(c.alpha_2, country_name(c.alpha_2)) for c in pycountry.countries]
    return tuple(sorted(rows, key=lambda row: row[1]))
