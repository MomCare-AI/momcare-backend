"""Feature switches in the console (Phase 16, design A2/X6).

- ``GET /api/platform-admin/features/`` -- the catalogue (locked ones too),
  with how many hospitals have each switched off;
- ``GET /api/platform-admin/hospitals/{id}/features/`` -- one hospital's;
- ``PUT /api/platform-admin/hospitals/{id}/features/{key}/`` -- ``{enabled,
  reason}``; a locked key refuses "off" (400 ``feature_locked``), "off" needs a
  reason (400 ``reason_required``), unknown key 404. Audited
  (``hospital.feature_enabled|disabled``).

Organisation data only, like every console view (no clinical data).
"""

from __future__ import annotations

from django.db.models import Count
from rest_framework import serializers, status
from rest_framework.response import Response

from momcare_platform.core.organization import features
from momcare_platform.core.organization.models import ModuleRegistry
from momcare_platform.core.platform_admin import services
from momcare_platform.core.platform_admin.api.console_views import (
    HOSPITAL_NOT_FOUND,
    PlatformConsoleView,
    get_hospital,
)

FEATURE_NOT_FOUND = {"detail": "No such feature.", "code": "unknown_feature"}


class FeatureSwitchInputSerializer(serializers.Serializer):
    enabled = serializers.BooleanField()
    reason = serializers.CharField(required=False, allow_blank=True, max_length=500, default="")

    def validate(self, attrs):
        unknown = sorted(set(self.initial_data) - set(self.fields))
        if unknown:
            raise serializers.ValidationError({key: ["Unknown field."] for key in unknown})
        return attrs


class FeatureCatalogueView(PlatformConsoleView):
    def get(self, request):
        off_counts = dict(
            ModuleRegistry.objects.filter(is_active=False)
            .values("module_key")
            .annotate(n=Count("id"))
            .values_list("module_key", "n")
        )
        rows = [
            {**row, "hospitals_switched_off": 0 if row["locked"] else off_counts.get(row["key"], 0)}
            for row in features.catalogue()
        ]
        return Response({"count": len(rows), "results": rows})


class HospitalFeatureListView(PlatformConsoleView):
    def get(self, request, organization_id):
        org = get_hospital(organization_id)
        if org is None:
            return Response(HOSPITAL_NOT_FOUND, status=status.HTTP_404_NOT_FOUND)
        return Response(
            {
                "organization_id": str(org.pk),
                "organization_name": org.name,
                "features": features.feature_rows(org.pk, with_actor=True),
            }
        )


class HospitalFeatureSwitchView(PlatformConsoleView):
    def put(self, request, organization_id, key):
        org = get_hospital(organization_id)
        if org is None:
            return Response(HOSPITAL_NOT_FOUND, status=status.HTTP_404_NOT_FOUND)
        if key not in features.BY_KEY:
            return Response(FEATURE_NOT_FOUND, status=status.HTTP_404_NOT_FOUND)
        body = FeatureSwitchInputSerializer(data=request.data)
        body.is_valid(raise_exception=True)
        try:
            services.set_feature(
                org,
                key,
                enabled=body.validated_data["enabled"],
                reason=body.validated_data["reason"],
                by=request.user,
                request=request,
            )
        except services.FeatureSwitchRefused as exc:
            return Response({"detail": str(exc), "code": exc.code}, status=status.HTTP_400_BAD_REQUEST)
        row = next(r for r in features.feature_rows(org.pk, with_actor=True) if r["key"] == key)
        return Response({"organization_id": str(org.pk), **row})
