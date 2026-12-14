"""Structured addresses on write serializers (decision D23).

Every serializer that writes an address composes ``StructuredAddressMixin``.
It accepts the country either way a client has it:

- ``country_code``: the ISO 3166-1 alpha-2 code (what the new pickers send);
- ``country``: a country name (what every client sent before Phase 1),
  matched exactly, case and spaces forgiven, never fuzzily.

Either way, what is stored is the code plus its display name, so the two can
never disagree. ``admin1`` (province / state) and ``admin2`` (district) are ids
from ``GET /api/meta/admin-areas/`` and must belong to that country, and a
district to that province. Choosing a province also fills the free-text
``state`` when it was left blank, so older screens that read ``state`` keep
showing something.

The work happens in ``to_internal_value`` -- after DRF's own field validation,
before any ``validate()`` -- so it applies even to serializers whose
``validate()`` does not call ``super()``.
"""

from __future__ import annotations

from typing import ClassVar

from rest_framework import serializers

from momcare_platform.core.common.countries import country_code_for, country_name, is_country_code
from momcare_platform.core.geo.models import AdminArea


class AddressInputSerializer(serializers.Serializer):
    """The four structured address inputs, declared once for plain (non-model)
    serializers to inherit. Required-ness is the mixin's job: either
    ``country`` or ``country_code`` satisfies it."""

    country = serializers.CharField(max_length=100, required=False, allow_blank=True)
    country_code = serializers.CharField(max_length=2, required=False, allow_blank=True)
    admin1 = serializers.PrimaryKeyRelatedField(
        queryset=AdminArea.objects.filter(level=AdminArea.LEVEL_1), required=False, allow_null=True
    )
    admin2 = serializers.PrimaryKeyRelatedField(
        queryset=AdminArea.objects.filter(level=AdminArea.LEVEL_2), required=False, allow_null=True
    )


class StructuredAddressMixin:
    #: True where an address is compulsory (registration, onboarding, profile).
    address_country_required: ClassVar[bool] = False

    def to_internal_value(self, data):
        try:
            value = super().to_internal_value(data)  # type: ignore[misc]
        except serializers.ValidationError as exc:
            # Report a missing country alongside the other missing fields, not
            # on a second round trip after they are fixed.
            if (
                self.address_country_required
                and not getattr(self, "partial", False)
                and isinstance(exc.detail, dict)
                and hasattr(data, "get")
                and not (data.get("country") or data.get("country_code"))
            ):
                exc.detail.setdefault("country", [serializers.ErrorDetail("Country is required.", code="required")])
            if (
                self.address_country_required
                and not getattr(self, "partial", False)
                and isinstance(exc.detail, dict)
                and hasattr(data, "get")
                and not (data.get("state") or data.get("admin1"))
            ):
                exc.detail.setdefault(
                    "state", [serializers.ErrorDetail("State / province is required.", code="required")]
                )
            raise
        self._resolve_address(value)
        return value

    def _resolve_address(self, value: dict) -> None:
        instance = getattr(self, "instance", None)
        partial = getattr(self, "partial", False)
        errors: dict[str, str] = {}

        country_touched = "country_code" in value or "country" in value
        code = (getattr(instance, "country_code", "") or "") if instance is not None else ""

        if country_touched:
            raw_code = (value.get("country_code") or "").strip()
            raw_name = (value.get("country") or "").strip()
            if raw_code:
                if not is_country_code(raw_code):
                    errors["country_code"] = "Unknown country code. Use an ISO 3166-1 alpha-2 code such as PK."
                code = raw_code.upper()
            elif raw_name:
                matched = country_code_for(raw_name)
                if matched is None:
                    errors["country"] = "Unknown country. Choose one from the country list."
                code = matched or ""
            else:
                code = ""

        if self.address_country_required and not code and (country_touched or not partial) and not errors:
            errors["country"] = "Country is required."
        if errors:
            raise serializers.ValidationError(errors)

        if country_touched:
            value["country_code"] = code
            value["country"] = country_name(code) if code else ""

        admin1 = value["admin1"] if "admin1" in value else getattr(instance, "admin1", None)
        admin2 = value["admin2"] if "admin2" in value else getattr(instance, "admin2", None)

        # A country change clears areas that belonged to the old country, unless
        # new ones came with it.
        if country_touched:
            if "admin1" not in value and admin1 is not None and admin1.country_id != code:
                value["admin1"] = admin1 = None
            if "admin2" not in value and admin2 is not None and admin2.country_id != code:
                value["admin2"] = admin2 = None

        # A province changed (or cleared) without a district: a district of the
        # old province goes with it, as on a country change. Kept, it was a
        # district with no province, or a 400 on a field the client never sent.
        if (
            "admin1" in value
            and "admin2" not in value
            and admin2 is not None
            and (admin1 is None or admin2.parent_id != admin1.pk)
        ):
            value["admin2"] = admin2 = None

        if admin2 is not None and admin1 is None and "admin2" in value:
            value["admin1"] = admin1 = admin2.parent

        if admin1 is not None and admin1.level != AdminArea.LEVEL_1:
            errors["admin1"] = "Choose a first-level area (province / state)."
        elif admin1 is not None and admin1.country_id != code:
            errors["admin1"] = "This province / state is not in the chosen country."
        if admin2 is not None:
            if admin2.level != AdminArea.LEVEL_2:
                errors["admin2"] = "Choose a second-level area (district)."
            elif admin2.country_id != code:
                errors["admin2"] = "This district is not in the chosen country."
            elif admin1 is not None and admin2.parent_id != admin1.pk:
                errors["admin2"] = "This district is not in the chosen province / state."
        if errors:
            raise serializers.ValidationError(errors)

        if "admin1" in value and admin1 is not None and not (value.get("state") or "").strip():
            current_state = getattr(instance, "state", "") if instance is not None else ""
            if "state" in value or not current_state:
                value["state"] = admin1.name

        # Where an address is compulsory, so is a state / province: typed, or
        # filled from the chosen admin1 above.
        if self.address_country_required:
            blanked = "state" in value and not (value.get("state") or "").strip()
            missing = not partial and not (value.get("state") or "").strip()
            if blanked or missing:
                raise serializers.ValidationError({"state": "State / province is required."})
