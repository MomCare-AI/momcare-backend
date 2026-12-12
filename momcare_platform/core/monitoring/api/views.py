"""Clinical contact logging endpoints -- monitoring sessions, notes, and the
tag catalogue they draw from.

Sessions/notes hang off a Patient (see models.py's own docstring for why,
not Pregnancy alone), reached through the caller's own hospital so another
tenant's patient can never be found this way. ClinicalTag hangs off either
an Organization or one of its Locations -- see ``visible_clinical_tags``.
"""

from django.conf import settings
from django.core.exceptions import ValidationError as DjangoValidationError
from django.db import IntegrityError, transaction
from django.db.models import Q
from django.utils import timezone
from rest_framework import status
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView

from momcare_platform.core.common.pagination import CataloguePagination, DefaultPagination
from momcare_platform.core.common.permissions import IsHospitalStaff, user_role_code
from momcare_platform.core.common.scoping import (
    OrganizationScopedQuerysetMixin,
    sees_all_locations_in_org,
    user_location_ids,
)
from momcare_platform.core.monitoring.api.permissions import IsOwnerOrHospitalAdmin
from momcare_platform.core.monitoring.api.serializers import (
    ClinicalTagSerializer,
    CombinedMonitoringSerializer,
    MonitoringNoteSerializer,
    MonitoringSessionSerializer,
    NoteEnhanceRequestSerializer,
    NoteTemplateSerializer,
    PatientStatusSerializer,
    StatusLabelSerializer,
)
from momcare_platform.core.monitoring.models import (
    ClinicalTag,
    MonitoringNote,
    MonitoringSession,
    NoteTemplate,
    PatientStatus,
    StatusLabel,
)
from momcare_platform.core.monitoring.services import (
    create_combined_monitoring,
    enhance_note_text,
    monitoring_period_totals,
    month_bounds,
)
from momcare_platform.core.patients.models import Patient

NO_HOSPITAL = {"detail": "This account is not attached to a hospital."}

# The author of a note, session or status, fetched as a separate query rather
# than joined. ``added_by`` is NOT NULL, so ``select_related`` is an INNER JOIN,
# and since Phase 11 a record can hold entries written by staff of the hospital
# she was transferred from -- users the reading hospital's RLS cannot see. The
# join then silently dropped those entries; a prefetch just leaves the name
# empty (the serializers default it to "").
AUTHOR = "added_by"


def visible_clinical_tags(request, org):
    """Tags this caller may see: their hospital's org-level tags, plus
    whichever locations they can see into -- every location for an admin,
    only their own assigned ones for a location-scoped role. Shared shape
    with ``services._tag_scope``, but that one is single-location (a note
    is filed at exactly one location); this one spans however many
    locations the caller themself can see.
    """
    qs = ClinicalTag.objects.filter(organization=org, location__isnull=True)
    if sees_all_locations_in_org(request.user):
        qs = qs | ClinicalTag.objects.filter(location__organization=org)
    else:
        qs = qs | ClinicalTag.objects.filter(location_id__in=user_location_ids(request.user))
    return qs.distinct()


class MonitoringView(OrganizationScopedQuerysetMixin, APIView):
    """Base for patient-scoped monitoring endpoints."""

    permission_classes = [IsAuthenticated, IsHospitalStaff]
    organization_lookup = "organization"

    def hospital_or_error(self, request):
        org = request.user.organization
        if org is None:
            return None, Response(NO_HOSPITAL, status=status.HTTP_404_NOT_FOUND)
        return org, None

    def get_patient_or_404(self, patient_id):
        """Scope first, then look up, so another hospital's patient
        resolves to nothing rather than being found and refused."""
        try:
            patient = self.scope_to_organization(Patient.objects.select_related("location")).get(pk=patient_id)
        except Patient.DoesNotExist, DjangoValidationError, ValueError:
            return None, Response({"detail": "Patient not found."}, status=status.HTTP_404_NOT_FOUND)
        return patient, None

    def resolve_month_range(self, request, patient):
        """``?year=&month=`` -- defaults to the current month in the
        patient's location timezone, same as Neuro_RPM's own
        month-totals endpoints. Returns ``(start, end, year, month, None)``
        on success, or ``(None, None, None, None, error_response)``.
        """
        now_local = timezone.localtime(timezone.now(), timezone=patient.location.timezone)
        try:
            # An empty value (``?year=&month=``, which Postman and many form
            # libraries send for an unset filter) means "not given", not a bad value.
            year = int(request.query_params.get("year") or now_local.year)
            month = int(request.query_params.get("month") or now_local.month)
        except ValueError:
            error = Response({"detail": "year and month must be integers."}, status=status.HTTP_400_BAD_REQUEST)
            return None, None, None, None, error
        if not 1 <= month <= 12:
            error = Response({"detail": "month must be between 1 and 12."}, status=status.HTTP_400_BAD_REQUEST)
            return None, None, None, None, error
        if not 1900 <= year <= 2100:  # year=0 or 10000 was a ValueError in month_bounds (500)
            error = Response({"detail": "year must be between 1900 and 2100."}, status=status.HTTP_400_BAD_REQUEST)
            return None, None, None, None, error
        start, end = month_bounds(year=year, month=month, tzinfo=patient.location.timezone)
        return start, end, year, month, None


class PatientMonitoringView(MonitoringView):
    """A patient's monitoring feed: sessions and notes merged into one
    chronological timeline, and creating a new contact (session, note, or
    both) atomically.
    """

    def _combined_entries(self, patient, *, start=None, end=None):
        sessions = patient.monitoring_sessions.select_related("pregnancy").prefetch_related(AUTHOR, "note__tags")
        standalone_notes = (
            patient.monitoring_notes.filter(session__isnull=True)
            .select_related("pregnancy")
            .prefetch_related(AUTHOR, "tags")
        )
        if start is not None and end is not None:
            sessions = sessions.filter(recorded_at__gte=start, recorded_at__lte=end)
            standalone_notes = standalone_notes.filter(recorded_at__gte=start, recorded_at__lte=end)

        entries = []
        for session in sessions:
            note = getattr(session, "note", None)
            entries.append(
                {
                    "recorded_at": session.recorded_at,
                    "session": MonitoringSessionSerializer(session).data,
                    "note": MonitoringNoteSerializer(note).data if note else None,
                },
            )
        for note in standalone_notes:
            entries.append(
                {
                    "recorded_at": note.recorded_at,
                    "session": None,
                    "note": MonitoringNoteSerializer(note).data,
                },
            )
        entries.sort(key=lambda entry: entry["recorded_at"], reverse=True)
        return entries

    def get(self, request, patient_id):
        """Scoped to one calendar month -- defaults to the current one in
        the patient's location timezone, ``?year=&month=`` to browse
        another -- with a ``totals`` block for that same month. Same shape
        as Neuro_RPM's combined endpoint, minus the per-program split
        MomCare has no use for.
        """
        _, error = self.hospital_or_error(request)
        if error:
            return error
        patient, missing = self.get_patient_or_404(patient_id)
        if missing:
            return missing

        start, end, year, month, error = self.resolve_month_range(request, patient)
        if error:
            return error

        entries = self._combined_entries(patient, start=start, end=end)
        totals = monitoring_period_totals(patient=patient, start=start, end=end)

        paginator = DefaultPagination()
        page = paginator.paginate_queryset(entries, request, view=self)
        body = paginator.get_paginated_response(page)
        body.data["totals"] = totals
        body.data["year"] = year
        body.data["month"] = month
        return body

    def post(self, request, patient_id):
        _, error = self.hospital_or_error(request)
        if error:
            return error
        patient, missing = self.get_patient_or_404(patient_id)
        if missing:
            return missing

        serializer = CombinedMonitoringSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        data = serializer.validated_data

        session, note = create_combined_monitoring(
            patient=patient,
            duration_seconds=data.get("duration_seconds"),
            recorded_at=data.get("recorded_at") or timezone.now(),
            added_by=request.user,
            note_text=data.get("note", ""),
            tags=data.get("tags", []),
            left_voicemail=data.get("left_voicemail", False),
            two_way_communication=data.get("two_way_communication", False),
        )
        payload = {
            "session": MonitoringSessionSerializer(session).data if session else None,
            "note": MonitoringNoteSerializer(note).data if note else None,
        }
        return Response(payload, status=status.HTTP_201_CREATED)


class PatientMonitoringSessionsView(MonitoringView):
    """This patient's sessions for one calendar month, with a ``totals``
    block -- "how much time has been logged". Defaults to the current
    month in the patient's location timezone; ``?year=&month=`` browses
    another."""

    def get(self, request, patient_id):
        _, error = self.hospital_or_error(request)
        if error:
            return error
        patient, missing = self.get_patient_or_404(patient_id)
        if missing:
            return missing

        start, end, year, month, error = self.resolve_month_range(request, patient)
        if error:
            return error

        sessions = (
            patient.monitoring_sessions.select_related("pregnancy")
            .prefetch_related(AUTHOR)
            .filter(recorded_at__gte=start, recorded_at__lte=end)
            .order_by("-recorded_at", "id")
        )
        totals = monitoring_period_totals(patient=patient, start=start, end=end)

        paginator = DefaultPagination()
        page = paginator.paginate_queryset(sessions, request, view=self)
        body = paginator.get_paginated_response(MonitoringSessionSerializer(page, many=True).data)
        body.data["totals"] = totals
        body.data["year"] = year
        body.data["month"] = month
        return body


class PatientMonitoringNotesView(MonitoringView):
    """This patient's notes only, with free-text and tag filtering --
    used to search a patient's clinical contact history."""

    def get(self, request, patient_id):
        _, error = self.hospital_or_error(request)
        if error:
            return error
        patient, missing = self.get_patient_or_404(patient_id)
        if missing:
            return missing

        notes = (
            patient.monitoring_notes.select_related("pregnancy", "session")
            .prefetch_related(AUTHOR, "tags")
            .order_by("-recorded_at", "id")
        )
        search = request.query_params.get("search")
        if search:
            notes = notes.filter(
                Q(note__icontains=search)
                | Q(tags__name__icontains=search)
                | Q(added_by__first_name__icontains=search)
                | Q(added_by__last_name__icontains=search),
            ).distinct()
        tag_id = request.query_params.get("tag_id")
        if tag_id:
            notes = notes.filter(tags__id=tag_id)

        paginator = DefaultPagination()
        page = paginator.paginate_queryset(notes, request, view=self)
        return paginator.get_paginated_response(MonitoringNoteSerializer(page, many=True).data)


class MonitoringSessionDetailView(OrganizationScopedQuerysetMixin, APIView):
    """A single session by id -- flat, not nested under its patient, the
    same way ``/alerts/<id>/`` is flat even though an Alert hangs off a
    Pregnancy."""

    permission_classes = [IsAuthenticated, IsHospitalStaff]
    organization_lookup = "patient__organization"

    def get_session_or_404(self, session_id):
        try:
            session = self.scope_to_organization(
                MonitoringSession.objects.select_related("patient", "pregnancy").prefetch_related(AUTHOR),
            ).get(pk=session_id)
        except MonitoringSession.DoesNotExist, DjangoValidationError, ValueError:
            return None, Response({"detail": "Monitoring session not found."}, status=status.HTTP_404_NOT_FOUND)
        return session, None

    def get(self, request, session_id):
        session, missing = self.get_session_or_404(session_id)
        if missing:
            return missing
        return Response(MonitoringSessionSerializer(session).data)

    def _update(self, request, session_id, *, partial):
        session, missing = self.get_session_or_404(session_id)
        if missing:
            return missing
        if not IsOwnerOrHospitalAdmin().has_object_permission(request, self, session):
            return Response(
                {"detail": "Only the staff member who logged this session, or a hospital admin, can edit it."},
                status=status.HTTP_403_FORBIDDEN,
            )
        serializer = MonitoringSessionSerializer(session, data=request.data, partial=partial)
        serializer.is_valid(raise_exception=True)
        serializer.save()
        return Response(serializer.data)

    def put(self, request, session_id):
        return self._update(request, session_id, partial=False)

    def patch(self, request, session_id):
        return self._update(request, session_id, partial=True)

    def delete(self, request, session_id):
        session, missing = self.get_session_or_404(session_id)
        if missing:
            return missing
        if not IsOwnerOrHospitalAdmin().has_object_permission(request, self, session):
            return Response(
                {"detail": "Only the staff member who logged this session, or a hospital admin, can delete it."},
                status=status.HTTP_403_FORBIDDEN,
            )
        session.delete()
        return Response(status=status.HTTP_204_NO_CONTENT)


class MonitoringNoteDetailView(OrganizationScopedQuerysetMixin, APIView):
    """A single note by id -- flat, same reasoning as sessions above."""

    permission_classes = [IsAuthenticated, IsHospitalStaff]
    organization_lookup = "patient__organization"

    def get_note_or_404(self, note_id):
        try:
            note = self.scope_to_organization(
                MonitoringNote.objects.select_related("patient", "pregnancy", "session").prefetch_related(
                    AUTHOR,
                    "tags",
                ),
            ).get(pk=note_id)
        except MonitoringNote.DoesNotExist, DjangoValidationError, ValueError:
            return None, Response({"detail": "Monitoring note not found."}, status=status.HTTP_404_NOT_FOUND)
        return note, None

    def get(self, request, note_id):
        note, missing = self.get_note_or_404(note_id)
        if missing:
            return missing
        return Response(MonitoringNoteSerializer(note).data)

    def _update(self, request, note_id, *, partial):
        note, missing = self.get_note_or_404(note_id)
        if missing:
            return missing
        if not IsOwnerOrHospitalAdmin().has_object_permission(request, self, note):
            return Response(
                {"detail": "Only the staff member who wrote this note, or a hospital admin, can edit it."},
                status=status.HTTP_403_FORBIDDEN,
            )
        serializer = MonitoringNoteSerializer(note, data=request.data, partial=partial)
        serializer.is_valid(raise_exception=True)
        serializer.save()
        return Response(serializer.data)

    def put(self, request, note_id):
        return self._update(request, note_id, partial=False)

    def patch(self, request, note_id):
        return self._update(request, note_id, partial=True)

    def delete(self, request, note_id):
        note, missing = self.get_note_or_404(note_id)
        if missing:
            return missing
        if not IsOwnerOrHospitalAdmin().has_object_permission(request, self, note):
            return Response(
                {"detail": "Only the staff member who wrote this note, or a hospital admin, can delete it."},
                status=status.HTTP_403_FORBIDDEN,
            )
        note.delete()
        return Response(status=status.HTTP_204_NO_CONTENT)


class MonitoringNoteEnhanceView(APIView):
    """AI-assist for a staff member actively drafting a note -- distinct
    from the AI Summary feature entirely (that reads structured patient
    data and writes new prose; this takes free text a person already
    wrote and only improves its wording, never the facts). Stateless: it
    doesn't touch any patient or note record, doesn't require a patient_id,
    and saving still only ever happens through the ordinary note
    create/update endpoints -- calling this is optional and can be done
    as many times as the staff member wants before they save."""

    permission_classes = [IsAuthenticated, IsHospitalStaff]

    def post(self, request):
        serializer = NoteEnhanceRequestSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        enhanced = enhance_note_text(serializer.validated_data["text"], organization_id=request.user.organization_id)
        if enhanced is None:
            return Response(
                {"detail": "The service is not working right now. Please try again later."},
                status=status.HTTP_503_SERVICE_UNAVAILABLE,
            )
        return Response({"enhanced_text": enhanced})


class CatalogueListMixin:
    """The three catalogue lists page through ``CataloguePagination`` (Phase 2:
    they returned every row). Same ``count``/``results`` keys as before."""

    def catalogue_page(self, queryset, serializer_class, request):
        paginator = CataloguePagination()
        page = paginator.paginate_queryset(queryset, request, view=self)
        return paginator.get_paginated_response(serializer_class(page, many=True).data)


class ClinicalTagListCreateView(CatalogueListMixin, APIView):
    """List: any hospital-side role (powers the tag picker). Create: hospital
    admins only -- a tag, even a location-scoped one, is shared configuration
    used across every note that references it, so adding one is a
    deliberate admin action, not a per-note side effect (ad-hoc tags typed
    inline during note creation still get auto-created -- see
    ``services.get_or_create_tags`` -- this endpoint is for curating the
    catalogue directly).
    """

    permission_classes = [IsAuthenticated, IsHospitalStaff]

    def hospital_or_error(self, request):
        org = request.user.organization
        if org is None:
            return None, Response(NO_HOSPITAL, status=status.HTTP_404_NOT_FOUND)
        return org, None

    def get(self, request):
        org, error = self.hospital_or_error(request)
        if error:
            return error
        tags = visible_clinical_tags(request, org).order_by("name")
        location_id = request.query_params.get("location_id")
        if location_id:
            tags = tags.filter(location_id=location_id)
        return self.catalogue_page(tags.order_by("name", "id"), ClinicalTagSerializer, request)

    def post(self, request):
        org, error = self.hospital_or_error(request)
        if error:
            return error
        if not (request.user.is_superuser or user_role_code(request.user) == settings.ROLE_HOSPITAL_ADMIN):
            return Response(
                {"detail": "Only a hospital admin can manage the tag catalogue."},
                status=status.HTTP_403_FORBIDDEN,
            )
        serializer = ClinicalTagSerializer(data=request.data, context={"request": request})
        serializer.is_valid(raise_exception=True)
        try:
            # The uniqueness constraints are conditional (organization+name
            # OR location+name), which DRF's ModelSerializer does not
            # auto-validate -- caught here rather than left to surface as a
            # raw 500. A savepoint (not the bare call) so a caught failure
            # doesn't poison the rest of this request's transaction.
            with transaction.atomic():
                serializer.save()
        except IntegrityError:
            return Response(
                {"name": ["A tag with this name already exists in this scope."]},
                status=status.HTTP_400_BAD_REQUEST,
            )
        return Response(serializer.data, status=status.HTTP_201_CREATED)


class ClinicalTagDetailView(APIView):
    """Read: any hospital-side role, within what they can see (see
    ``visible_clinical_tags``). Edit/delete: hospital admins only."""

    permission_classes = [IsAuthenticated, IsHospitalStaff]

    def hospital_or_error(self, request):
        org = request.user.organization
        if org is None:
            return None, Response(NO_HOSPITAL, status=status.HTTP_404_NOT_FOUND)
        return org, None

    def get_tag_or_404(self, request, org, tag_id):
        try:
            tag = visible_clinical_tags(request, org).get(pk=tag_id)
        except ClinicalTag.DoesNotExist, DjangoValidationError, ValueError:
            return None, Response({"detail": "Clinical tag not found."}, status=status.HTTP_404_NOT_FOUND)
        return tag, None

    def get(self, request, tag_id):
        org, error = self.hospital_or_error(request)
        if error:
            return error
        tag, missing = self.get_tag_or_404(request, org, tag_id)
        if missing:
            return missing
        return Response(ClinicalTagSerializer(tag).data)

    def _admin_or_403(self, request):
        if request.user.is_superuser or user_role_code(request.user) == settings.ROLE_HOSPITAL_ADMIN:
            return None
        return Response(
            {"detail": "Only a hospital admin can manage the tag catalogue."},
            status=status.HTTP_403_FORBIDDEN,
        )

    def _update(self, request, tag_id, *, partial):
        org, error = self.hospital_or_error(request)
        if error:
            return error
        forbidden = self._admin_or_403(request)
        if forbidden:
            return forbidden
        tag, missing = self.get_tag_or_404(request, org, tag_id)
        if missing:
            return missing
        serializer = ClinicalTagSerializer(tag, data=request.data, partial=partial, context={"request": request})
        serializer.is_valid(raise_exception=True)
        try:
            with transaction.atomic():
                serializer.save()
        except IntegrityError:
            return Response(
                {"name": ["A tag with this name already exists in this scope."]},
                status=status.HTTP_400_BAD_REQUEST,
            )
        return Response(serializer.data)

    def put(self, request, tag_id):
        return self._update(request, tag_id, partial=False)

    def patch(self, request, tag_id):
        return self._update(request, tag_id, partial=True)

    def delete(self, request, tag_id):
        org, error = self.hospital_or_error(request)
        if error:
            return error
        forbidden = self._admin_or_403(request)
        if forbidden:
            return forbidden
        tag, missing = self.get_tag_or_404(request, org, tag_id)
        if missing:
            return missing
        tag.delete()
        return Response(status=status.HTTP_204_NO_CONTENT)


def visible_note_templates(request, org):
    """Same visibility rule as ``visible_clinical_tags``: org-level templates
    (visible from every branch), plus whichever locations the caller can see
    into."""
    qs = NoteTemplate.objects.filter(organization=org, location__isnull=True)
    if sees_all_locations_in_org(request.user):
        qs = qs | NoteTemplate.objects.filter(location__organization=org)
    else:
        qs = qs | NoteTemplate.objects.filter(location_id__in=user_location_ids(request.user))
    return qs.distinct()


class NoteTemplateListCreateView(CatalogueListMixin, APIView):
    """List: any hospital-side role (powers the template picker -- content is
    copied client-side into a new note, MomCare never records which template
    a note came from, same as the reference implementation). Create: hospital
    admins only -- a template is shared configuration, curating it is a
    deliberate admin action, same reasoning as ``ClinicalTagListCreateView``.
    """

    permission_classes = [IsAuthenticated, IsHospitalStaff]

    def hospital_or_error(self, request):
        org = request.user.organization
        if org is None:
            return None, Response(NO_HOSPITAL, status=status.HTTP_404_NOT_FOUND)
        return org, None

    def get(self, request):
        org, error = self.hospital_or_error(request)
        if error:
            return error
        templates = visible_note_templates(request, org).order_by("title")
        location_id = request.query_params.get("location_id")
        if location_id:
            templates = templates.filter(location_id=location_id)
        return self.catalogue_page(templates.order_by("title", "id"), NoteTemplateSerializer, request)

    def post(self, request):
        org, error = self.hospital_or_error(request)
        if error:
            return error
        if not (request.user.is_superuser or user_role_code(request.user) == settings.ROLE_HOSPITAL_ADMIN):
            return Response(
                {"detail": "Only a hospital admin can manage the note template catalogue."},
                status=status.HTTP_403_FORBIDDEN,
            )
        serializer = NoteTemplateSerializer(data=request.data, context={"request": request})
        serializer.is_valid(raise_exception=True)
        try:
            with transaction.atomic():
                serializer.save(created_by=request.user, updated_by=request.user)
        except IntegrityError:
            return Response(
                {"title": ["A note template with this title already exists in this scope."]},
                status=status.HTTP_400_BAD_REQUEST,
            )
        return Response(serializer.data, status=status.HTTP_201_CREATED)


class NoteTemplateDetailView(APIView):
    """Read: any hospital-side role, within what they can see (see
    ``visible_note_templates``). Edit/delete: hospital admins only."""

    permission_classes = [IsAuthenticated, IsHospitalStaff]

    def hospital_or_error(self, request):
        org = request.user.organization
        if org is None:
            return None, Response(NO_HOSPITAL, status=status.HTTP_404_NOT_FOUND)
        return org, None

    def get_template_or_404(self, request, org, template_id):
        try:
            template = visible_note_templates(request, org).get(pk=template_id)
        except NoteTemplate.DoesNotExist, DjangoValidationError, ValueError:
            return None, Response({"detail": "Note template not found."}, status=status.HTTP_404_NOT_FOUND)
        return template, None

    def get(self, request, template_id):
        org, error = self.hospital_or_error(request)
        if error:
            return error
        template, missing = self.get_template_or_404(request, org, template_id)
        if missing:
            return missing
        return Response(NoteTemplateSerializer(template).data)

    def _admin_or_403(self, request):
        if request.user.is_superuser or user_role_code(request.user) == settings.ROLE_HOSPITAL_ADMIN:
            return None
        return Response(
            {"detail": "Only a hospital admin can manage the note template catalogue."},
            status=status.HTTP_403_FORBIDDEN,
        )

    def _update(self, request, template_id, *, partial):
        org, error = self.hospital_or_error(request)
        if error:
            return error
        forbidden = self._admin_or_403(request)
        if forbidden:
            return forbidden
        template, missing = self.get_template_or_404(request, org, template_id)
        if missing:
            return missing
        serializer = NoteTemplateSerializer(
            template,
            data=request.data,
            partial=partial,
            context={"request": request},
        )
        serializer.is_valid(raise_exception=True)
        try:
            with transaction.atomic():
                serializer.save(updated_by=request.user)
        except IntegrityError:
            return Response(
                {"title": ["A note template with this title already exists in this scope."]},
                status=status.HTTP_400_BAD_REQUEST,
            )
        return Response(serializer.data)

    def put(self, request, template_id):
        return self._update(request, template_id, partial=False)

    def patch(self, request, template_id):
        return self._update(request, template_id, partial=True)

    def delete(self, request, template_id):
        org, error = self.hospital_or_error(request)
        if error:
            return error
        forbidden = self._admin_or_403(request)
        if forbidden:
            return forbidden
        template, missing = self.get_template_or_404(request, org, template_id)
        if missing:
            return missing
        template.delete()
        return Response(status=status.HTTP_204_NO_CONTENT)


def visible_status_labels(request, org):
    """Same visibility rule as ``visible_clinical_tags``: org-level labels,
    plus whichever locations the caller can see into."""
    qs = StatusLabel.objects.filter(organization=org, location__isnull=True)
    if sees_all_locations_in_org(request.user):
        qs = qs | StatusLabel.objects.filter(location__organization=org)
    else:
        qs = qs | StatusLabel.objects.filter(location_id__in=user_location_ids(request.user))
    return qs.distinct()


class StatusLabelListCreateView(CatalogueListMixin, APIView):
    """List: any hospital-side role (powers the status picker). Create:
    hospital admins only -- same reasoning as ``ClinicalTagListCreateView``:
    the catalogue is shared configuration, curating it is a deliberate admin
    action, not a per-status side effect (logging a status on a patient never
    requires or touches this catalogue -- see ``PatientStatus``'s own
    docstring for the decoupling).
    """

    permission_classes = [IsAuthenticated, IsHospitalStaff]

    def hospital_or_error(self, request):
        org = request.user.organization
        if org is None:
            return None, Response(NO_HOSPITAL, status=status.HTTP_404_NOT_FOUND)
        return org, None

    def get(self, request):
        org, error = self.hospital_or_error(request)
        if error:
            return error
        labels = visible_status_labels(request, org).order_by("name")
        location_id = request.query_params.get("location_id")
        if location_id:
            labels = labels.filter(location_id=location_id)
        return self.catalogue_page(labels.order_by("name", "id"), StatusLabelSerializer, request)

    def post(self, request):
        org, error = self.hospital_or_error(request)
        if error:
            return error
        if not (request.user.is_superuser or user_role_code(request.user) == settings.ROLE_HOSPITAL_ADMIN):
            return Response(
                {"detail": "Only a hospital admin can manage the status catalogue."},
                status=status.HTTP_403_FORBIDDEN,
            )
        serializer = StatusLabelSerializer(data=request.data, context={"request": request})
        serializer.is_valid(raise_exception=True)
        try:
            with transaction.atomic():
                serializer.save()
        except IntegrityError:
            return Response(
                {"name": ["A status with this name already exists in this scope."]},
                status=status.HTTP_400_BAD_REQUEST,
            )
        return Response(serializer.data, status=status.HTTP_201_CREATED)


class StatusLabelDetailView(APIView):
    """Read: any hospital-side role, within what they can see (see
    ``visible_status_labels``). Edit/delete: hospital admins only."""

    permission_classes = [IsAuthenticated, IsHospitalStaff]

    def hospital_or_error(self, request):
        org = request.user.organization
        if org is None:
            return None, Response(NO_HOSPITAL, status=status.HTTP_404_NOT_FOUND)
        return org, None

    def get_label_or_404(self, request, org, label_id):
        try:
            label = visible_status_labels(request, org).get(pk=label_id)
        except StatusLabel.DoesNotExist, DjangoValidationError, ValueError:
            return None, Response({"detail": "Status label not found."}, status=status.HTTP_404_NOT_FOUND)
        return label, None

    def get(self, request, label_id):
        org, error = self.hospital_or_error(request)
        if error:
            return error
        label, missing = self.get_label_or_404(request, org, label_id)
        if missing:
            return missing
        return Response(StatusLabelSerializer(label).data)

    def _admin_or_403(self, request):
        if request.user.is_superuser or user_role_code(request.user) == settings.ROLE_HOSPITAL_ADMIN:
            return None
        return Response(
            {"detail": "Only a hospital admin can manage the status catalogue."},
            status=status.HTTP_403_FORBIDDEN,
        )

    def _update(self, request, label_id, *, partial):
        org, error = self.hospital_or_error(request)
        if error:
            return error
        forbidden = self._admin_or_403(request)
        if forbidden:
            return forbidden
        label, missing = self.get_label_or_404(request, org, label_id)
        if missing:
            return missing
        serializer = StatusLabelSerializer(label, data=request.data, partial=partial, context={"request": request})
        serializer.is_valid(raise_exception=True)
        try:
            with transaction.atomic():
                serializer.save()
        except IntegrityError:
            return Response(
                {"name": ["A status with this name already exists in this scope."]},
                status=status.HTTP_400_BAD_REQUEST,
            )
        return Response(serializer.data)

    def put(self, request, label_id):
        return self._update(request, label_id, partial=False)

    def patch(self, request, label_id):
        return self._update(request, label_id, partial=True)

    def delete(self, request, label_id):
        org, error = self.hospital_or_error(request)
        if error:
            return error
        forbidden = self._admin_or_403(request)
        if forbidden:
            return forbidden
        label, missing = self.get_label_or_404(request, org, label_id)
        if missing:
            return missing
        label.delete()
        return Response(status=status.HTTP_204_NO_CONTENT)


class PatientStatusListCreateView(MonitoringView):
    """This patient's status timeline -- full history, newest first -- and
    logging a new entry. Nested under the patient, same shape as
    ``PatientMonitoringNotesView``.
    """

    def get(self, request, patient_id):
        _, error = self.hospital_or_error(request)
        if error:
            return error
        patient, missing = self.get_patient_or_404(patient_id)
        if missing:
            return missing

        statuses = patient.statuses.prefetch_related(AUTHOR).order_by("-created_at")
        paginator = DefaultPagination()
        page = paginator.paginate_queryset(statuses, request, view=self)
        return paginator.get_paginated_response(PatientStatusSerializer(page, many=True).data)

    def post(self, request, patient_id):
        _, error = self.hospital_or_error(request)
        if error:
            return error
        patient, missing = self.get_patient_or_404(patient_id)
        if missing:
            return missing

        serializer = PatientStatusSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        entry = serializer.save(patient=patient, pregnancy=patient.current_pregnancy, added_by=request.user)
        return Response(PatientStatusSerializer(entry).data, status=status.HTTP_201_CREATED)


class PatientStatusDetailView(OrganizationScopedQuerysetMixin, APIView):
    """A single patient status entry by id -- flat, same reasoning as
    sessions/notes above."""

    permission_classes = [IsAuthenticated, IsHospitalStaff]
    organization_lookup = "patient__organization"

    def get_status_entry_or_404(self, status_id):
        try:
            entry = self.scope_to_organization(
                PatientStatus.objects.select_related("patient", "pregnancy").prefetch_related(AUTHOR),
            ).get(pk=status_id)
        except PatientStatus.DoesNotExist, DjangoValidationError, ValueError:
            return None, Response({"detail": "Patient status not found."}, status=status.HTTP_404_NOT_FOUND)
        return entry, None

    def get(self, request, status_id):
        entry, missing = self.get_status_entry_or_404(status_id)
        if missing:
            return missing
        return Response(PatientStatusSerializer(entry).data)

    def _update(self, request, status_id, *, partial):
        entry, missing = self.get_status_entry_or_404(status_id)
        if missing:
            return missing
        if not IsOwnerOrHospitalAdmin().has_object_permission(request, self, entry):
            return Response(
                {"detail": "Only the staff member who logged this status, or a hospital admin, can edit it."},
                status=status.HTTP_403_FORBIDDEN,
            )
        serializer = PatientStatusSerializer(entry, data=request.data, partial=partial)
        serializer.is_valid(raise_exception=True)
        serializer.save()
        return Response(serializer.data)

    def put(self, request, status_id):
        return self._update(request, status_id, partial=False)

    def patch(self, request, status_id):
        return self._update(request, status_id, partial=True)

    def delete(self, request, status_id):
        entry, missing = self.get_status_entry_or_404(status_id)
        if missing:
            return missing
        if not IsOwnerOrHospitalAdmin().has_object_permission(request, self, entry):
            return Response(
                {"detail": "Only the staff member who logged this status, or a hospital admin, can delete it."},
                status=status.HTTP_403_FORBIDDEN,
            )
        entry.delete()
        return Response(status=status.HTTP_204_NO_CONTENT)
