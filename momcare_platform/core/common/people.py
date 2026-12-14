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


def written_elsewhere(author_id, organization_id) -> bool:
    """Was this entry written by an account of another hospital (one she was
    transferred from)? Read under the bypass -- the reading hospital cannot
    see that account -- and only its hospital id leaves. An unknown author
    (None) counts as written here."""
    if author_id is None:
        return False
    from momcare_platform.core.common.rls import bypass_rls  # noqa: PLC0415
    from momcare_platform.core.users.models import User  # noqa: PLC0415

    with bypass_rls():
        author_org = User.objects.filter(pk=author_id).values_list("organization_id", flat=True).first()
    return author_org != organization_id
