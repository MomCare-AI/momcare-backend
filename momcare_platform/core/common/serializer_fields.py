"""Serializer fields shared by more than one app."""

from __future__ import annotations

from decimal import Decimal

from rest_framework import serializers


class CoordinateField(serializers.FloatField):
    """A GPS coordinate as phones send it (often 7+ decimals), rounded to the
    6 the column keeps (about 11 cm).

    A ``DecimalField(decimal_places=6)`` refused a raw phone fix such as
    31.520412345 with a 400 (DRF checks the places before any rounding), so an
    SOS or a field worker's home location failed on its first real use.
    """

    def to_internal_value(self, data):
        value = super().to_internal_value(data)
        return Decimal(str(round(value, 6)))


def latitude_field(**kwargs) -> CoordinateField:
    return CoordinateField(min_value=-90, max_value=90, **kwargs)


def longitude_field(**kwargs) -> CoordinateField:
    return CoordinateField(min_value=-180, max_value=180, **kwargs)
