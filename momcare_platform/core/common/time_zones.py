"""A hospital's time zone, derived from its country when the country has only one.

Every hospital used to start on UTC and nobody changed it (the field is optional and free text), so a
Pakistan hospital's "clinic time" ran five hours early: a lab report collected on a date was stamped
09:00 UTC (2 PM in Karachi), and every "today" window and report period was shifted the same way.
Seen live on 10 Dec 2026. Like the region, the zone is derived, never asked, when the answer is
unambiguous; a country with several zones (US, Brazil, Russia...) returns None and keeps the default
for its admin to choose.

The table is IANA's own ``zone.tab`` from the ``tzdata`` package already installed for ``zoneinfo``,
so it stays current with the time zone database instead of a hand-kept copy.
"""

from __future__ import annotations

from functools import cache
from importlib import resources


@cache
def _zones_by_country() -> dict[str, tuple[str, ...]]:
    text = resources.files("tzdata.zoneinfo").joinpath("zone.tab").read_text(encoding="utf-8")
    zones: dict[str, list[str]] = {}
    for line in text.splitlines():
        if not line or line.startswith("#"):
            continue
        code, _coordinates, zone = line.split("\t")[:3]
        zones.setdefault(code, []).append(zone)
    return {code: tuple(names) for code, names in zones.items()}


def timezone_for_country(country_code: str | None) -> str | None:
    """The IANA zone for an ISO alpha-2 code when the country has exactly one, else None."""
    if not country_code:
        return None
    zones = _zones_by_country().get(country_code.strip().upper(), ())
    return zones[0] if len(zones) == 1 else None
