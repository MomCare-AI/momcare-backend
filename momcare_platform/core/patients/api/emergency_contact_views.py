"""Emergency contacts (Phase 7, MC-003).

Web (hospital staff): ``GET|POST /api/patients/{id}/emergency-contacts/`` and
``GET|PATCH|DELETE /api/patients/{id}/emergency-contacts/{contact_id}/``.
Reached through ``PatientScopedView`` -- scoped to the caller's hospital first,
then looked up -- so another hospital's patient (or a contact of one) is 404.

Mobile (her own): ``GET|POST /api/my-emergency-contacts/`` and
``PATCH|DELETE /api/my-emergency-contacts/{contact_id}/``. Before enrolment her
contacts are kept on her account (no hospital yet); once a hospital enrols her
they are her record's. Her side filters on her own identity under
``bypass_rls`` like every ``PatientSelfView``.

DELETE deactivates (records are never physically deleted) and is refused for
her last contact: a woman always has somebody to call.
"""

from __future__ import annotations

from rest_framework import status
from rest_framework.response import Response

from momcare_platform.core.patients import emergency_contacts as service
from momcare_platform.core.patients.api.serializers import EmergencyContactSerializer
from momcare_platform.core.patients.api.views import PatientScopedView, PatientSelfView

NOT_FOUND = {"detail": "Emergency contact not found."}


def _list(owner) -> dict:
    rows = EmergencyContactSerializer(service.contacts_for(owner), many=True).data
    return {"count": len(rows), "results": rows}


def _create(owner, request) -> Response:
    serializer = EmergencyContactSerializer(data=request.data)
    serializer.is_valid(raise_exception=True)
    try:
        contact = service.create_contact(owner, dict(serializer.validated_data))
    except service.EmergencyContactError as exc:
        return Response({"detail": str(exc)}, status=status.HTTP_400_BAD_REQUEST)
    return Response(EmergencyContactSerializer(contact).data, status=status.HTTP_201_CREATED)


def _update(contact, request) -> Response:
    serializer = EmergencyContactSerializer(contact, data=request.data, partial=True)
    serializer.is_valid(raise_exception=True)
    data = {key: value for key, value in serializer.validated_data.items() if key in request.data}
    try:
        contact = service.update_contact(contact, data)
    except service.EmergencyContactError as exc:
        return Response({"detail": str(exc)}, status=status.HTTP_400_BAD_REQUEST)
    return Response(EmergencyContactSerializer(contact).data)


def _delete(contact, request) -> Response:
    try:
        service.remove_contact(contact, by=request.user)
    except service.EmergencyContactError as exc:
        return Response({"detail": str(exc)}, status=status.HTTP_400_BAD_REQUEST)
    return Response(status=status.HTTP_204_NO_CONTENT)


# ── A patient's contacts (hospital staff, web) ───────────────────────────────


class _PatientContactsBase(PatientScopedView):
    def patient_or_error(self, request, patient_id):
        _, error = self.hospital_or_error(request)
        if error:
            return None, error
        return self.get_patient_or_404(patient_id)


class PatientEmergencyContactListView(_PatientContactsBase):
    def get(self, request, patient_id):
        patient, missing = self.patient_or_error(request, patient_id)
        if missing:
            return missing
        return Response(_list(patient))

    def post(self, request, patient_id):
        patient, missing = self.patient_or_error(request, patient_id)
        if missing:
            return missing
        return _create(patient, request)


class PatientEmergencyContactDetailView(_PatientContactsBase):
    def _contact(self, request, patient_id, contact_id):
        patient, missing = self.patient_or_error(request, patient_id)
        if missing:
            return None, missing
        contact = service.get_contact(patient, contact_id)
        if contact is None:
            return None, Response(NOT_FOUND, status=status.HTTP_404_NOT_FOUND)
        return contact, None

    def get(self, request, patient_id, contact_id):
        contact, missing = self._contact(request, patient_id, contact_id)
        return missing or Response(EmergencyContactSerializer(contact).data)

    def patch(self, request, patient_id, contact_id):
        contact, missing = self._contact(request, patient_id, contact_id)
        return missing or _update(contact, request)

    def delete(self, request, patient_id, contact_id):
        contact, missing = self._contact(request, patient_id, contact_id)
        return missing or _delete(contact, request)


# ── Her own contacts (mobile) ────────────────────────────────────────────────


class MyEmergencyContactListView(PatientSelfView):
    def get(self, request):
        return Response(_list(service.owner_for_user(request.user)))

    def post(self, request):
        return _create(service.owner_for_user(request.user), request)


class MyEmergencyContactDetailView(PatientSelfView):
    def _contact(self, request, contact_id):
        contact = service.get_contact(service.owner_for_user(request.user), contact_id)
        if contact is None:
            return None, Response(NOT_FOUND, status=status.HTTP_404_NOT_FOUND)
        return contact, None

    def get(self, request, contact_id):
        contact, missing = self._contact(request, contact_id)
        return missing or Response(EmergencyContactSerializer(contact).data)

    def patch(self, request, contact_id):
        contact, missing = self._contact(request, contact_id)
        return missing or _update(contact, request)

    def delete(self, request, contact_id):
        contact, missing = self._contact(request, contact_id)
        return missing or _delete(contact, request)
