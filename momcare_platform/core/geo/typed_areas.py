"""An address's province and district from the words typed into it.

The portal's hospital registration, branches, patient enrolment and her profile
keep the province and city as text only (``state``, ``city``); the structured
``admin1``/``admin2`` are filled only where a picker exists (the NGO forms). So a
hospital's ambulance request carried no area and reached no NGO (local
end-to-end check, 17 Dec 2026). Routing uses these words when no area is set.

Exact names only (case and outer spaces ignored): a name that is unknown, or
that more than one area carries, gives nothing -- never a guess, so a request
is never sent to an area she does not live in.
"""

from __future__ import annotations

from momcare_platform.core.geo.models import AdminArea


def _one(queryset) -> AdminArea | None:
    found = list(queryset[:2])
    return found[0] if len(found) == 1 else None


def areas_named(country_code: str | None, province: str | None, city: str | None):
    """``(admin1, admin2)`` for the typed words, either ``None`` when not exact.

    A district is looked up under the province when the province is known; when
    the province's words match nothing, a district name that only one district
    of the country carries still gives that district and its province.
    """
    code = (country_code or "").strip().upper()
    province = (province or "").strip()
    city = (city or "").strip()
    if not code or not (province or city):
        return None, None
    areas = AdminArea.objects.filter(country_id=code)
    admin1 = _one(areas.filter(level=AdminArea.LEVEL_1, name__iexact=province)) if province else None
    if admin1 is not None:
        admin2 = _one(areas.filter(level=AdminArea.LEVEL_2, parent=admin1, name__iexact=city)) if city else None
        return admin1, admin2
    if not city:
        return None, None
    admin2 = _one(areas.filter(level=AdminArea.LEVEL_2, name__iexact=city).select_related("parent"))
    if admin2 is None or admin2.parent is None:
        return None, None
    return admin2.parent, admin2
