"""Reading "who did this" safely across a hospital boundary (Phase 11).

Since a patient can be transferred (D24), her record can hold entries made by
staff of the hospital she came from. Those users are invisible to the hospital
now reading the record (``users_user`` RLS), so a lazy foreign-key read raises
``DoesNotExist`` and an ``INNER JOIN`` silently drops the row. Serializers that
name an author read it through ``related_or_none`` (and list views prefetch,
never join, NOT NULL author columns): the name is then simply empty.
"""

from __future__ import annotations

from django.core.exceptions import ObjectDoesNotExist


def related_or_none(obj, field: str):
    """``obj.<field>``, or None when the related row cannot be read."""
    try:
        return getattr(obj, field)
    except ObjectDoesNotExist:
        return None
