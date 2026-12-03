"""``GET /api/organization/me/features/`` -- the hospital's own feature
switches (Phase 16, design A2/X6). Read-only for the hospital: only the
platform admin switches (console, audited; master design section 9 question 6,
default).

Every hospital staff member reads it -- it is where the portal learns which
screens to show. (The design also put the map on ``/api/auth/me/``; the staff
``/auth/me`` response is pinned key for key by the live portal's contract test,
so it stays exactly as it was, and her app's ``/auth/me`` carries the map.)
``features`` is the full rows (with the reason a feature was switched off);
``enabled`` the plain effective ``{key: on}`` map.
"""

from __future__ import annotations

from rest_framework import status
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView

from momcare_platform.core.common.permissions import IsHospitalStaff
from momcare_platform.core.organization import features

NO_HOSPITAL = {"detail": "This account is not attached to a hospital."}


class MyFeaturesView(APIView):
    permission_classes = [IsAuthenticated, IsHospitalStaff]

    def get(self, request):
        organization_id = request.user.organization_id
        if organization_id is None:
            return Response(NO_HOSPITAL, status=status.HTTP_404_NOT_FOUND)
        return Response(
            {
                "organization_id": str(organization_id),
                "enabled": features.features_for(organization_id),
                "features": features.feature_rows(organization_id),
                "switched_by": "platform",
                "detail": "Feature switches are set by the MomCare platform team. Contact support to change one.",
            }
        )
