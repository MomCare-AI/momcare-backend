"""Filling the country and admin-area tables.

Each loader takes the model classes as arguments so the same code runs from a
data migration (historical models) and from ``manage.py load_admin_areas``
(the real ones). All loaders are idempotent: a re-run updates names and adds
what is missing, and never deletes, because addresses point at these rows.
"""

from __future__ import annotations

from collections.abc import Iterable

import pycountry

from momcare_platform.core.common.countries import country_name

SOURCE_ISO = "iso3166-2"
SOURCE_GEONAMES = "geonames"
SOURCE_SEED = "seed"


def load_countries(Country) -> int:  # noqa: N803 - a model class, named like one
    """Every ISO 3166-1 country. Returns how many rows were created."""
    existing = set(Country.objects.values_list("code", flat=True))
    created = 0
    for c in pycountry.countries:
        name = country_name(c.alpha_2)
        if c.alpha_2 in existing:
            Country.objects.filter(code=c.alpha_2).exclude(name=name).update(name=name)
            continue
        Country.objects.create(code=c.alpha_2, name=name, alpha_3=c.alpha_3)
        created += 1
    return created


def load_iso_subdivisions(Country, AdminArea, country_codes: Iterable[str] | None = None) -> int:  # noqa: N803
    """ISO 3166-2 subdivisions: top-level ones as level 1, their children as
    level 2. The two deeper ISO entries that exist (three levels down) are left
    out -- the pickers stop at the district."""
    wanted = {code.upper() for code in country_codes} if country_codes else None
    subs = [s for s in pycountry.subdivisions if wanted is None or s.country_code in wanted]
    known = set(Country.objects.values_list("code", flat=True))
    existing = {row.code: row for row in AdminArea.objects.filter(source=SOURCE_ISO)}
    created = 0

    def upsert(sub, level, parent):
        nonlocal created
        row = existing.get(sub.code)
        if row is None:
            row = AdminArea.objects.create(
                country_id=sub.country_code,
                level=level,
                parent=parent,
                name=sub.name,
                code=sub.code,
                subdivision_type=sub.type or "",
                source=SOURCE_ISO,
            )
            existing[sub.code] = row
            created += 1
        elif row.name != sub.name:
            row.name = sub.name
            row.save(update_fields=["name"])
        return row

    for sub in subs:
        if sub.parent_code is None and sub.country_code in known:
            upsert(sub, 1, None)
    for sub in subs:
        if sub.parent_code is None or sub.country_code not in known:
            continue
        parent = existing.get(sub.parent_code)
        if parent is not None and parent.level == 1:
            upsert(sub, 2, parent)
    return created


def _rows(text: str) -> Iterable[list[str]]:
    for line in text.splitlines():
        if not line.strip() or line.startswith("#"):
            continue
        yield line.split("\t")


def _matching_district(AdminArea, parent, name: str, ascii_name: str):  # noqa: N803
    """An unlinked level-2 row of ``parent`` with this name (case-insensitive,
    the name or its ASCII form, with or without a trailing "District")."""
    candidates = {name.strip(), ascii_name.strip()}
    for text in list(candidates):
        if text.lower().endswith(" district"):
            candidates.add(text[: -len(" district")].strip())
    rows = AdminArea.objects.filter(parent=parent, level=2, geonames_code="")
    for text in candidates:
        if text:
            match = rows.filter(name__iexact=text).first()
            if match is not None:
                return match
    return None


def load_geonames(Country, AdminArea, *, admin1_text: str, admin2_text: str = "") -> tuple[int, int]:  # noqa: N803
    """GeoNames ``admin1CodesASCII.txt`` and ``admin2Codes.txt``.

    Format (tab separated): ``CC.ADM1<TAB>name<TAB>ascii name<TAB>geonameid``
    and ``CC.ADM1.ADM2<TAB>name<TAB>ascii name<TAB>geonameid``.

    A GeoNames first-level area that matches an ISO row of the same country by
    name (case-insensitive, on either the name or the ASCII name) is linked to
    it instead of duplicated, so a province picked before the load stays the
    same row after it. Returns (level-1 created, level-2 created).
    """
    known = set(Country.objects.values_list("code", flat=True))
    by_geonames: dict[str, object] = {row.geonames_code: row for row in AdminArea.objects.exclude(geonames_code="")}
    created_1 = created_2 = 0

    for cols in _rows(admin1_text):
        if len(cols) < 3:
            continue
        gcode, name, ascii_name = cols[0], cols[1], cols[2]
        country = gcode.split(".")[0]
        if country not in known or gcode in by_geonames:
            continue
        match = (
            AdminArea.objects.filter(country_id=country, level=1, geonames_code="").filter(name__iexact=name).first()
            or AdminArea.objects.filter(country_id=country, level=1, geonames_code="")
            .filter(name__iexact=ascii_name)
            .first()
        )
        if match is not None:
            match.geonames_code = gcode
            match.save(update_fields=["geonames_code"])
            by_geonames[gcode] = match
            continue
        by_geonames[gcode] = AdminArea.objects.create(
            country_id=country,
            level=1,
            name=name,
            code=gcode,
            geonames_code=gcode,
            source=SOURCE_GEONAMES,
        )
        created_1 += 1

    for cols in _rows(admin2_text):
        if len(cols) < 3:
            continue
        gcode, name = cols[0], cols[1]
        ascii_name = cols[2] if len(cols) > 2 else name
        parts = gcode.split(".")
        if len(parts) != 3 or parts[0] not in known or gcode in by_geonames:
            continue
        parent = by_geonames.get(f"{parts[0]}.{parts[1]}")
        if parent is None:
            continue
        # A district already there under the same province (the seeded
        # Pakistan districts, an ISO 3166-2 second level) is linked, as the
        # provinces are -- before this the picker showed it twice and saved
        # addresses pointed at the copy GeoNames never knew.
        match = _matching_district(AdminArea, parent, name, ascii_name)
        if match is not None:
            match.geonames_code = gcode
            match.save(update_fields=["geonames_code"])
            by_geonames[gcode] = match
            continue
        by_geonames[gcode] = AdminArea.objects.create(
            country_id=parts[0],
            level=2,
            parent=parent,
            name=name,
            code=gcode,
            geonames_code=gcode,
            source=SOURCE_GEONAMES,
        )
        created_2 += 1

    return created_1, created_2


# A small, verifiable set of Pakistan's districts (second-level areas) so the
# district picker has real rows for demos and tests before GeoNames is loaded.
# Each is a district of the named province by the province's own district list;
# codes are left blank because the official GeoNames codes were not available
# to check against when this was written (the loader fills geonames_code later).
PAKISTAN_DISTRICTS = {
    "PK-PB": ["Lahore", "Rawalpindi", "Faisalabad", "Multan", "Gujranwala", "Sialkot", "Bahawalpur", "Sargodha"],
    "PK-SD": ["Karachi Central", "Karachi East", "Karachi South", "Hyderabad", "Sukkur", "Larkana"],
    "PK-KP": ["Peshawar", "Abbottabad", "Mardan", "Swat"],
    "PK-BA": ["Quetta", "Gwadar"],
}


def seed_pakistan_districts(AdminArea) -> int:  # noqa: N803
    created = 0
    for province_code, districts in PAKISTAN_DISTRICTS.items():
        province = AdminArea.objects.filter(code=province_code).first()
        if province is None:
            continue
        for name in districts:
            _, made = AdminArea.objects.get_or_create(
                country_id="PK",
                level=2,
                parent=province,
                name=name,
                defaults={"source": SOURCE_SEED, "subdivision_type": "District"},
            )
            created += int(made)
    return created


def backfill_country_codes(models_with_address) -> dict[str, list[str]]:
    """Set ``country_code`` from the free-text ``country`` on every row that has
    a country but no code, and rewrite ``country`` to the display name of the
    code it matched. Returns the country texts that matched nothing, per model
    label, so they can be reported and fixed by hand rather than guessed.
    """
    from momcare_platform.core.common.countries import country_code_for  # noqa: PLC0415

    unmatched: dict[str, list[str]] = {}
    for model in models_with_address:
        label = model._meta.label
        texts = model.objects.filter(country_code="").exclude(country="").values_list("country", flat=True).distinct()
        for text in list(texts):
            code = country_code_for(text)
            if code is None:
                unmatched.setdefault(label, []).append(text)
                continue
            model.objects.filter(country_code="", country=text).update(country_code=code, country=country_name(code))
    return unmatched
