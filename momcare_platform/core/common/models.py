"""Shared abstract models.

- ``UUIDPrimaryKeyModel`` — UUID primary key by default for every first-party model.
- ``TimeStampedModel`` — created/updated timestamps.
- ``AddressMixin`` — structured (queryable) postal address columns.
- ``Deactivatable`` — soft-deactivation (records are never physically deleted).
"""

import uuid

from django.db import models


class UUIDPrimaryKeyModel(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)

    class Meta:
        abstract = True


class TimeStampedModel(models.Model):
    created_at = models.DateTimeField(auto_now_add=True, db_index=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        abstract = True


class AddressMixin(models.Model):
    """Structured address columns (preferred over JSON so they can be queried,
    validated, and used for downstream automation)."""

    address_line1 = models.CharField(max_length=255, blank=True)
    address_line2 = models.CharField(max_length=255, blank=True)
    city = models.CharField(max_length=120, blank=True)
    state = models.CharField(max_length=120, blank=True)
    postal_code = models.CharField(max_length=20, blank=True)
    # The country's display name. Since Phase 1 it is written from
    # ``country_code`` (never the other way round), so the two always agree.
    country = models.CharField(max_length=100, blank=True)
    # Structured address (decision D23). ``country_code`` is the ISO 3166-1
    # alpha-2 code and the value everything derives from (the model region,
    # the care plan's country). ``admin1`` / ``admin2`` are the province/state
    # and district from the geo reference tables. ``state`` and ``city`` stay
    # as free text beside them: not every district has been loaded for every
    # country, and an address must still be recordable when it has not.
    country_code = models.CharField(max_length=2, blank=True, db_index=True)
    admin1 = models.ForeignKey(
        "geo.AdminArea",
        null=True,
        blank=True,
        on_delete=models.PROTECT,
        related_name="+",
    )
    admin2 = models.ForeignKey(
        "geo.AdminArea",
        null=True,
        blank=True,
        on_delete=models.PROTECT,
        related_name="+",
    )

    class Meta:
        abstract = True

    def save(self, *args, **kwargs):
        # The code and the name must never disagree, whichever one a caller set.
        # The API serializers set both; this covers every other writer (Django
        # admin, demo_setup, a shell, an older code path). Whichever column
        # changed since the row was read wins: a new code rewrites the name, a
        # new recognisable name rewrites the code. An unrecognisable name keeps
        # the code it had (an unmatched country is reported, never guessed).
        from momcare_platform.core.common.countries import country_code_for, country_name  # noqa: PLC0415

        loaded_country, loaded_code = getattr(self, "_country_as_loaded", (None, None))
        changed: set[str] = set()
        if self.country_code and self.country_code != loaded_code:
            name = country_name(self.country_code)
            if name and name != self.country:
                self.country = name
                changed.add("country")
        elif self.country and (self.country != loaded_country or not self.country_code):
            code = country_code_for(self.country)
            if code and code != self.country_code:
                self.country_code = code
                changed.add("country_code")
        update_fields = kwargs.get("update_fields")
        if changed and update_fields is not None and {"country", "country_code"} & set(update_fields):
            kwargs["update_fields"] = {*update_fields, *changed}
        super().save(*args, **kwargs)
        self._country_as_loaded = (self.country, self.country_code)

    @classmethod
    def from_db(cls, db, field_names, values, **kwargs):
        instance = super().from_db(db, field_names, values, **kwargs)
        # What the row held when read, so save() can tell which of the two
        # country columns a caller changed.
        instance._country_as_loaded = (  # type: ignore[assignment]
            instance.__dict__.get("country"),
            instance.__dict__.get("country_code"),
        )
        return instance


class Deactivatable(models.Model):
    """Soft-deactivation. Physical deletes are disallowed for these records;
    deactivation is auditable (when / by whom / why)."""

    is_active = models.BooleanField(default=True, db_index=True)
    deactivated_at = models.DateTimeField(null=True, blank=True)
    deactivated_by = models.ForeignKey(
        "users.User",
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="+",
    )
    deactivation_reason = models.TextField(blank=True)

    class Meta:
        abstract = True

    def deactivate(self, *, by=None, reason: str = "") -> None:
        from django.utils import timezone

        self.is_active = False
        self.deactivated_at = timezone.now()
        self.deactivated_by = by
        self.deactivation_reason = reason
        # "updated_at" isn't Deactivatable's own field — it assumes a concrete
        # model also mixes in TimeStampedModel, true everywhere this is
        # actually used, but not something mypy can see at this abstract base.
        self.save(
            update_fields=[
                "is_active",
                "deactivated_at",
                "deactivated_by",
                "deactivation_reason",
                "updated_at",  # type: ignore[misc]
            ],
        )

    def reactivate(self) -> None:
        self.is_active = True
        self.deactivated_at = None
        self.deactivated_by = None
        self.deactivation_reason = ""
        # See the matching note in deactivate() above.
        self.save(
            update_fields=[
                "is_active",
                "deactivated_at",
                "deactivated_by",
                "deactivation_reason",
                "updated_at",  # type: ignore[misc]
            ],
        )
