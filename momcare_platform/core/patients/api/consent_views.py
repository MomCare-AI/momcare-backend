"""Consent endpoints (Phase 4, D22).

Mobile (her own): ``GET /api/my-consents/``, ``PUT|PATCH /api/my-consents/{purpose}/``.
Web (hospital staff): ``GET|POST /api/patients/{id}/consents/`` and
``GET /api/patients/{id}/consents/history/``.

The staff side reaches the patient through ``PatientScopedView`` -- scoped to
the user's hospital first, then looked up -- so another hospital's patient is
404. Her side filters on ``request.user`` under ``bypass_rls`` like every
``PatientSelfView``: a pre-enrolment consent has no hospital for a tenant
session to see.
"""

from __future__ import annotations

from rest_framework import serializers, status
from rest_framework.response import Response

from momcare_platform.core.common.pagination import DefaultPagination
from momcare_platform.core.common.people import related_or_none
from momcare_platform.core.common.rls import bypass_rls
from momcare_platform.core.patients import consents as consent_service
from momcare_platform.core.patients.api.views import PatientScopedView, PatientSelfView
from momcare_platform.core.patients.models import (
    CONSENT_STATUS_CHOICES,
    CONSENT_VIA_PATIENT_APP,
    CONSENT_VIA_STAFF,
    PatientConsentEvent,
)


def _who(user) -> dict | None:
    if user is None:
        return None
    return {"id": str(user.pk), "name": user.full_name or user.email, "role_code": user.role_code}


def consent_payload(purpose: str, row, current_version: str | None = None) -> dict:
    """One purpose's current state. ``status`` is ``not_recorded`` when she was
    never asked -- which ``has_consent`` treats as no, like a withdrawal."""
    if current_version is None:
        current_version = consent_service.current_text_version(purpose)
    return {
        "purpose": purpose,
        "label": consent_service.PURPOSE_LABELS[purpose],
        "status": row.status if row is not None else "not_recorded",
        "granted": row is not None and row.status == "granted",
        "text_version": row.text_version if row is not None else None,
        "current_text_version": current_version,
        "changed_at": row.changed_at if row is not None else None,
        "recorded_via": row.recorded_via if row is not None else None,
        "recorded_by": _who(row.recorded_by) if row is not None else None,
    }


def state_payload(subject) -> dict:
    state = consent_service.current_state(subject)
    # Phase 20: one read of the published text versions for every purpose.
    versions = consent_service.all_text_versions()
    results = [
        consent_payload(purpose, state[purpose], (versions.get(purpose) or [""])[-1])
        for purpose in consent_service.PURPOSES
    ]
    return {"count": len(results), "results": results}


class ConsentChangeSerializer(serializers.Serializer):
    status = serializers.ChoiceField(choices=CONSENT_STATUS_CHOICES)
    text_version = serializers.CharField(max_length=32, required=False, allow_blank=True)

    def validate(self, attrs):
        purpose = self.context["purpose"]
        version = (attrs.get("text_version") or "").strip()
        known = consent_service.text_versions(purpose)
        if version and version not in known:
            raise serializers.ValidationError(
                {"text_version": f"Unknown text version for {purpose}. Known: {', '.join(known)}."},
            )
        attrs["text_version"] = version or consent_service.current_text_version(purpose)
        return attrs


class StaffConsentSerializer(ConsentChangeSerializer):
    purpose = serializers.ChoiceField(choices=consent_service.PURPOSES)
    note = serializers.CharField(max_length=500, required=False, allow_blank=True, default="")

    def validate(self, attrs):
        self.context["purpose"] = attrs["purpose"]
        return super().validate(attrs)


class ConsentEventSerializer(serializers.ModelSerializer):
    recorded_by = serializers.SerializerMethodField()

    class Meta:
        model = PatientConsentEvent
        fields = [
            "id",
            "purpose",
            "status",
            "previous_status",
            "text_version",
            "recorded_via",
            "recorded_by",
            "note",
            "created_at",
        ]
        read_only_fields = fields

    def get_recorded_by(self, obj):
        return _who(related_or_none(obj, "recorded_by"))


# ── Her own consents (mobile) ────────────────────────────────────────────────


class MyConsentListView(PatientSelfView):
    def get(self, request):
        return Response(state_payload(request.user))


class MyConsentDetailView(PatientSelfView):
    def put(self, request, purpose):
        if purpose not in consent_service.PURPOSES:
            return Response({"detail": "Unknown consent purpose."}, status=status.HTTP_404_NOT_FOUND)
        serializer = ConsentChangeSerializer(data=request.data, context={"purpose": purpose})
        serializer.is_valid(raise_exception=True)
        row, changed = consent_service.record_consent(
            purpose=purpose,
            status=serializer.validated_data["status"],
            text_version=serializer.validated_data["text_version"],
            user=request.user,
            recorded_by=request.user,
            recorded_via=CONSENT_VIA_PATIENT_APP,
        )
        state = consent_service.current_state(request.user)
        return Response({**consent_payload(purpose, state[purpose]), "changed": changed})

    patch = put


# ── A patient's consents (hospital staff, web) ───────────────────────────────


class PatientConsentListView(PatientScopedView):
    def get(self, request, patient_id):
        _, error = self.hospital_or_error(request)
        if error:
            return error
        patient, missing = self.get_patient_or_404(patient_id)
        if missing:
            return missing
        return Response(state_payload(patient))

    def post(self, request, patient_id):
        _, error = self.hospital_or_error(request)
        if error:
            return error
        patient, missing = self.get_patient_or_404(patient_id)
        if missing:
            return missing
        serializer = StaffConsentSerializer(data=request.data, context={})
        serializer.is_valid(raise_exception=True)
        data = serializer.validated_data
        _row, changed = consent_service.record_consent(
            purpose=data["purpose"],
            status=data["status"],
            text_version=data["text_version"],
            note=data.get("note", ""),
            patient=patient,
            recorded_by=request.user,
            recorded_via=CONSENT_VIA_STAFF,
        )
        state = consent_service.current_state(patient)
        return Response(
            {**consent_payload(data["purpose"], state[data["purpose"]]), "changed": changed},
            status=status.HTTP_201_CREATED if changed else status.HTTP_200_OK,
        )


class PatientConsentHistoryView(PatientScopedView):
    def get(self, request, patient_id):
        _, error = self.hospital_or_error(request)
        if error:
            return error
        patient, missing = self.get_patient_or_404(patient_id)
        if missing:
            return missing
        consent_ids = [row.pk for row in consent_service.consents_for(patient)]
        purpose = request.query_params.get("purpose")
        with bypass_rls():
            # Her rows were found through her own identity above; the events
            # are read by those ids only.
            events = PatientConsentEvent.objects.filter(consent_id__in=consent_ids).select_related("recorded_by__role")
            if purpose:
                events = events.filter(purpose=purpose)
            paginator = DefaultPagination()
            page = paginator.paginate_queryset(events.order_by("-created_at"), request, view=self)
            data = ConsentEventSerializer(page, many=True).data
        return paginator.get_paginated_response(data)
