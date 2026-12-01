"""Countries and administrative areas: the reference tables behind every
structured address (decision D23).

Reference data, not tenant data: the same list of Pakistan's provinces serves
every hospital, so these tables carry no ``organization`` and no RLS policy.
Nothing here is PHI; a row says "Punjab is a province of Pakistan", never who
lives there.

``AdminArea`` holds both levels the pickers need: level 1 (province / state /
region) and level 2 (district / county), with ``parent`` linking a district to
its province. Two sources fill it:

- ISO 3166-2 subdivisions (shipped with ``pycountry``), loaded by migration so
  every country has its first-level areas from day one;
- GeoNames ``admin1CodesASCII.txt`` / ``admin2Codes.txt`` (CC BY 4.0), loaded
  by ``manage.py load_admin_areas`` where districts are wanted. GeoNames was not
  reachable from the build environment, so it is a command, not a migration.

Rows are never deleted (addresses point at them with ``PROTECT``); a loader
only adds or renames.
"""

from __future__ import annotations

from django.db import models
from django.db.models.functions import Lower


class Country(models.Model):
    """One ISO 3166-1 country. ``code`` (alpha-2) is the key every address
    stores in ``country_code``."""

    code = models.CharField(max_length=2, primary_key=True)
    name = models.CharField(max_length=100)
    alpha_3 = models.CharField(max_length=3, blank=True)

    class Meta:
        ordering = ["name"]
        verbose_name_plural = "countries"

    def __str__(self) -> str:
        return f"{self.name} ({self.code})"


class AdminArea(models.Model):
    """A first- or second-level administrative area of one country."""

    LEVEL_1 = 1
    LEVEL_2 = 2
    LEVEL_CHOICES = [(LEVEL_1, "First level (province / state)"), (LEVEL_2, "Second level (district)")]

    SOURCE_ISO = "iso3166-2"
    SOURCE_GEONAMES = "geonames"
    SOURCE_SEED = "seed"
    SOURCE_CHOICES = [
        (SOURCE_ISO, "ISO 3166-2"),
        (SOURCE_GEONAMES, "GeoNames"),
        (SOURCE_SEED, "Seeded"),
    ]

    country = models.ForeignKey(Country, on_delete=models.PROTECT, related_name="admin_areas")
    level = models.PositiveSmallIntegerField(choices=LEVEL_CHOICES)
    parent = models.ForeignKey(
        "self",
        null=True,
        blank=True,
        on_delete=models.PROTECT,
        related_name="children",
    )
    name = models.CharField(max_length=200)
    # The ISO 3166-2 code ("PK-PB") or the GeoNames code ("PK.04", "PK.04.1234")
    # -- whichever source created the row. Unique when present.
    code = models.CharField(max_length=40, blank=True)
    # Set when a GeoNames file has been matched to this row, so a re-run of the
    # loader updates rather than duplicates.
    geonames_code = models.CharField(max_length=40, blank=True, db_index=True)
    subdivision_type = models.CharField(max_length=80, blank=True)
    source = models.CharField(max_length=20, choices=SOURCE_CHOICES)

    class Meta:
        ordering = ["name"]
        indexes = [
            models.Index(fields=["country", "level"]),
            models.Index(Lower("name"), name="geo_adminarea_name_lower"),
        ]
        constraints = [
            models.UniqueConstraint(
                fields=["code"],
                condition=~models.Q(code=""),
                name="geo_adminarea_code_unique",
            ),
        ]

    def __str__(self) -> str:
        return f"{self.name} ({self.country_id}, level {self.level})"
