"""Object-level permission for monitoring records: edit/delete is
restricted to the record's own author, or a hospital_admin -- role gating
(who may create/list at all) is handled separately by the ``HasRole``
classes in ``core.common.permissions``.
"""

from __future__ import annotations

from django.conf import settings
from rest_framework.permissions import BasePermission

from momcare_platform.core.common.permissions import user_role_code


class IsOwnerOrHospitalAdmin(BasePermission):
    def has_permission(self, request, view) -> bool:
        return True

    def has_object_permission(self, request, view, obj) -> bool:
        user = request.user
        if obj.added_by_id == user.id or user.is_superuser:
            return True
        if user_role_code(user) != settings.ROLE_HOSPITAL_ADMIN:
            return False
        # Only over her own hospital's staff's entries. After a transfer her
        # record carries notes written at the sending hospital; the receiving
        # admin could edit or delete them (and a delete is physical).
        return _author_organization_id(obj.added_by_id) == user.organization_id


def _author_organization_id(user_id):
    """The author's hospital, read under the bypass: the reading hospital's
    session cannot see another hospital's accounts."""
    from momcare_platform.core.common.rls import bypass_rls  # noqa: PLC0415
    from momcare_platform.core.users.models import User  # noqa: PLC0415

    with bypass_rls():
        return User.objects.filter(pk=user_id).values_list("organization_id", flat=True).first()
