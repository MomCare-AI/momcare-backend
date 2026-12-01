"""Load countries and administrative areas.

    manage.py load_admin_areas                       # ISO 3166-1/3166-2 (already done by migration; re-run is safe)
    manage.py load_admin_areas --geonames-admin1 PATH_OR_URL [--geonames-admin2 PATH_OR_URL]
    manage.py load_admin_areas --seed-pakistan-districts
    manage.py load_admin_areas --report-unmatched    # codes for free-text countries; lists what matched nothing

GeoNames files: https://download.geonames.org/export/dump/admin1CodesASCII.txt
and admin2Codes.txt. They are published under CC BY 4.0, which allows this use
with attribution ("GeoNames, geonames.org") -- shown in the picker endpoints'
``source`` metadata and the Phase 1 design doc.
"""

from __future__ import annotations

import urllib.request
from pathlib import Path

from django.core.management.base import BaseCommand, CommandError
from django.db import transaction

from momcare_platform.core.geo import loaders
from momcare_platform.core.geo.models import AdminArea, Country


def _read(source: str) -> str:
    if source.startswith(("http://", "https://")):
        try:
            with urllib.request.urlopen(source, timeout=60) as response:  # noqa: S310 - operator-supplied URL
                return response.read().decode("utf-8")
        except OSError as exc:
            raise CommandError(f"Could not download {source}: {exc}") from exc
    path = Path(source)
    if not path.exists():
        raise CommandError(f"No such file: {source}")
    return path.read_text(encoding="utf-8")


class Command(BaseCommand):
    help = "Load ISO countries/subdivisions, and optionally GeoNames admin areas."

    def add_arguments(self, parser):
        parser.add_argument("--geonames-admin1", help="Path or URL of GeoNames admin1CodesASCII.txt")
        parser.add_argument("--geonames-admin2", help="Path or URL of GeoNames admin2Codes.txt")
        parser.add_argument(
            "--seed-pakistan-districts",
            action="store_true",
            help="Add the small built-in set of Pakistan districts (demo/test data).",
        )
        parser.add_argument(
            "--report-unmatched",
            action="store_true",
            help="Backfill country codes from free-text countries and list any that match no ISO country.",
        )

    def handle(self, *args, **options):
        with transaction.atomic():
            countries = loaders.load_countries(Country)
            subdivisions = loaders.load_iso_subdivisions(Country, AdminArea)
            self.stdout.write(f"ISO: {countries} countries and {subdivisions} subdivisions added.")

            if options["geonames_admin2"] and not options["geonames_admin1"]:
                raise CommandError("--geonames-admin2 needs --geonames-admin1 (districts hang off provinces).")
            if options["geonames_admin1"]:
                admin1 = _read(options["geonames_admin1"])
                admin2 = _read(options["geonames_admin2"]) if options["geonames_admin2"] else ""
                made_1, made_2 = loaders.load_geonames(Country, AdminArea, admin1_text=admin1, admin2_text=admin2)
                self.stdout.write(f"GeoNames: {made_1} first-level and {made_2} second-level areas added.")

            if options["seed_pakistan_districts"]:
                made = loaders.seed_pakistan_districts(AdminArea)
                self.stdout.write(f"Seed: {made} Pakistan districts added.")

            if options["report_unmatched"]:
                self._report_unmatched()

    def _report_unmatched(self) -> None:
        from django.apps import apps  # noqa: PLC0415

        from momcare_platform.core.common.rls import bypass_rls  # noqa: PLC0415

        labels = [
            ("organization", "Organization"),
            ("locations", "Location"),
            ("patients", "Patient"),
            ("users", "User"),
        ]
        with bypass_rls():
            unmatched = loaders.backfill_country_codes([apps.get_model(a, m) for a, m in labels])
        if not unmatched:
            self.stdout.write("Every stored country has an ISO code.")
        for label, texts in unmatched.items():
            self.stdout.write(f"{label}: no ISO country for {sorted(texts)!r}")
