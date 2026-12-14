"""Health camps, programmes, beneficiaries and reports (Phase 10B).

NGO portal views compose ``NgoScopedQuerysetMixin`` (scope first; another NGO's
id is a 404). Her app's ``/api/health-camps/`` lists upcoming camps of verified
NGOs through the bypass, filtered here (the Phase 10A area-directory pattern).
"""

from __future__ import annotations

import csv
import io
import math
from datetime import date, timedelta
from decimal import Decimal

from django.core.exceptions import ValidationError as DjangoValidationError
from django.db.models import Count, Q
from django.http import HttpResponse
from django.utils import timezone
from django.utils.dateparse import parse_date
from rest_framework import status
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView

from momcare_platform.core.common.countries import is_country_code
from momcare_platform.core.common.pagination import DefaultPagination
from momcare_platform.core.common.permissions import IsNgoAdmin, IsNgoMember
from momcare_platform.core.common.rls import bypass_rls
from momcare_platform.core.common.scoping import NgoScopedQuerysetMixin
from momcare_platform.core.ngo.api.serializers import resolve_area
from momcare_platform.core.users.models import User
from momcare_platform.modules.pregnancy.outreach import services
from momcare_platform.modules.pregnancy.outreach.api.serializers import (
    BeneficiaryUpdateSerializer,
    CampSerializer,
    CompleteCampSerializer,
    EnrolSerializer,
    ProgrammeSerializer,
    ReasonSerializer,
    beneficiary_page,
    beneficiary_payload,
    camp_payload,
    programme_payload,
    public_camp_payload,
)
from momcare_platform.modules.pregnancy.outreach.models import (
    Beneficiary,
    HealthCamp,
    HealthCampCoordinator,
    Programme,
)

CAMP_NOT_FOUND = {"detail": "Health camp not found."}
PROGRAMME_NOT_FOUND = {"detail": "Programme not found."}
BENEFICIARY_NOT_FOUND = {"detail": "Beneficiary not found."}
MAX_RADIUS_KM = 200


def _error(exc: services.OutreachError) -> Response:
    body: dict = {"detail": str(exc), "code": exc.code}
    if exc.field:
        body[exc.field] = [str(exc)]
    return Response(body, status=exc.status)


def _get(queryset, pk):
    try:
        return queryset.get(pk=pk)
    except queryset.model.DoesNotExist, DjangoValidationError, ValueError, TypeError:
        return None


class NgoOutreachView(NgoScopedQuerysetMixin, APIView):
    permission_classes = [IsAuthenticated, IsNgoMember]

    def paginate(self, rows, build):
        paginator = DefaultPagination()
        page = paginator.paginate_queryset(rows, self.request, view=self)
        return paginator.get_paginated_response([build(row) for row in page])


# ── Camps ───────────────────────────────────────────────────────────────────


class CampBase(NgoOutreachView):
    def camps(self):
        return self.scope_to_ngo(HealthCamp.objects.all()).select_related("admin1", "admin2")

    def get_camp(self, camp_id):
        return _get(self.camps(), camp_id)

    def coordinators(self, camp: HealthCamp) -> list[dict]:
        rows = HealthCampCoordinator.objects.filter(camp=camp).select_related("user").order_by("assigned_at")
        return [{"id": str(r.user_id), "name": r.user.get_full_name() or r.user.email} for r in rows]

    def body(self, camp: HealthCamp) -> dict:
        return camp_payload(self.get_camp(camp.pk), coordinators=self.coordinators(camp))

    def save(self, camp: HealthCamp, data: dict, *, partial: bool) -> Response | None:
        code = (data.get("country_code") or camp.country_code or "PK").upper()
        if not is_country_code(code):
            return Response({"country_code": ["Unknown country code."]}, status=status.HTTP_400_BAD_REQUEST)
        if "admin1" in data or "admin2" in data:  # a PATCH of the district alone was ignored
            camp.admin1, camp.admin2 = resolve_area(code, data.get("admin1", camp.admin1_id), data.get("admin2"))
            camp.country_code = code
        if "programme" in data:
            if data["programme"] is None:
                camp.programme = None
            else:
                programme = _get(self.scope_to_ngo(Programme.objects.all()), data["programme"])
                if programme is None:
                    return Response({"programme": ["Choose one of your programmes."]}, status=400)
                camp.programme = programme
        for field in (
            "title",
            "description",
            "services",
            "starts_at",
            "ends_at",
            "address",
            "latitude",
            "longitude",
            "resources",
            "expected_attendance",
        ):
            if field in data:
                value = data[field]
                setattr(camp, field, value.strip() if isinstance(value, str) else value)
        if camp.ends_at <= camp.starts_at:
            return Response({"ends_at": ["The camp must end after it starts."]}, status=400)
        if (camp.ends_at - camp.starts_at).days > 14:  # also for a PATCH of one end only
            return Response({"ends_at": ["A camp runs for at most 14 days."]}, status=400)
        members = None
        if "coordinators" in data:
            ids = list(dict.fromkeys(data["coordinators"]))
            # Only active members of this NGO; anyone else is simply not found.
            members = list(self.scope_to_ngo(User.objects.filter(is_active=True, pk__in=ids)))
            if len(members) != len(ids):
                return Response({"coordinators": ["Choose active members of your NGO."]}, status=400)
        camp.save()
        if members is not None:
            HealthCampCoordinator.objects.filter(camp=camp).exclude(user__in=members).delete()
            for member in members:
                HealthCampCoordinator.objects.get_or_create(camp=camp, user=member, defaults={"ngo_id": camp.ngo_id})
        return None


class CampListView(CampBase):
    """``GET /api/ngo/camps/`` -- ``?status=``, ``?upcoming=true``,
    ``?from=YYYY-MM-DD&to=``. ``POST`` schedules a camp."""

    def get(self, request):
        queryset = self.camps().order_by("starts_at")
        params = request.query_params
        if params.get("status") in dict(HealthCamp.STATUS_CHOICES):
            queryset = queryset.filter(status=params["status"])
        if params.get("upcoming") == "true":
            queryset = services.camp_filter_upcoming(queryset)
        try:
            # The reports' rule: a bad or impossible date (2026-02-30) is a 400, never a 500.
            start, end = _period_params(params)
        except services.OutreachError as exc:
            return _error(exc)
        if start:
            queryset = queryset.filter(starts_at__date__gte=start)
        if end:
            queryset = queryset.filter(starts_at__date__lte=end)
        return self.paginate(queryset, camp_payload)

    def post(self, request):
        body = CampSerializer(data=request.data)
        body.is_valid(raise_exception=True)
        data = body.validated_data
        if data["starts_at"] < timezone.now() - timedelta(days=1):
            return Response({"starts_at": ["Schedule a camp from today onwards."]}, status=400)
        camp = HealthCamp(ngo_id=request.user.ngo_id, created_by=request.user)
        camp.starts_at, camp.ends_at = data["starts_at"], data["ends_at"]
        refused = self.save(camp, data, partial=False)
        if refused is not None:
            return refused
        return Response(self.body(camp), status=status.HTTP_201_CREATED)


class CampDetailView(CampBase):
    """``GET``; ``PATCH`` any field while scheduled."""

    def get(self, request, camp_id):
        camp = self.get_camp(camp_id)
        if camp is None:
            return Response(CAMP_NOT_FOUND, status=status.HTTP_404_NOT_FOUND)
        return Response(self.body(camp))

    def patch(self, request, camp_id):
        # Locked: the save writes every field, and over a concurrent complete or
        # cancel it wrote "scheduled" back.
        camp = _get(self.camps().select_for_update(of=("self",)), camp_id)
        if camp is None:
            return Response(CAMP_NOT_FOUND, status=status.HTTP_404_NOT_FOUND)
        if camp.status != HealthCamp.STATUS_SCHEDULED:
            return Response(
                {"detail": f"This camp is {camp.status}; it can no longer be edited.", "code": "not_editable"},
                status=status.HTTP_400_BAD_REQUEST,
            )
        body = CampSerializer(data=request.data, partial=True)
        body.is_valid(raise_exception=True)
        refused = self.save(camp, body.validated_data, partial=True)
        if refused is not None:
            return refused
        return Response(self.body(camp))


class CampActionView(CampBase):
    """``POST /api/ngo/camps/{id}/complete/ {actual_attendance, note?}`` and
    ``.../cancel/ {reason}``."""

    camp_action = ""

    def post(self, request, camp_id):
        camp = self.get_camp(camp_id)
        if camp is None:
            return Response(CAMP_NOT_FOUND, status=status.HTTP_404_NOT_FOUND)
        try:
            if self.camp_action == "complete":
                body = CompleteCampSerializer(data=request.data)
                body.is_valid(raise_exception=True)
                services.complete_camp(
                    camp, actual_attendance=body.validated_data["actual_attendance"], note=body.validated_data["note"]
                )
            else:
                body = ReasonSerializer(data=request.data)
                body.is_valid(raise_exception=True)
                services.cancel_camp(camp, reason=body.validated_data["reason"])
        except services.OutreachError as exc:
            return _error(exc)
        return Response(self.body(camp))


class NearbyCampListView(APIView):
    """``GET /api/health-camps/`` -- "List Nearby Camps" (her app; allowed
    before enrolment, D18). ``?latitude=&longitude=&radius_km=`` (default 50,
    at most 200) or ``?admin1=&admin2=``; with neither, her profile's area.
    Upcoming, scheduled camps of verified NGOs only, nearest (or soonest)
    first. Read through the bypass and filtered here."""

    permission_classes = [IsAuthenticated]

    def get(self, request):
        from momcare_platform.core.ngo.models import Ngo  # noqa: PLC0415

        params = request.query_params
        try:
            lat = Decimal(params["latitude"]) if params.get("latitude") else None
            lng = Decimal(params["longitude"]) if params.get("longitude") else None
            radius = float(params.get("radius_km") or 50)
            # "NaN" parses but cannot be compared (InvalidOperation below the try).
            if any(v is not None and not v.is_finite() for v in (lat, lng)) or not math.isfinite(radius):
                raise ValueError
        except ArithmeticError, ValueError:
            return Response({"latitude": ["Send numbers for latitude, longitude and radius_km."]}, status=400)
        if (lat is None) != (lng is None) or (
            lat is not None and lng is not None and not (-90 <= lat <= 90 and -180 <= lng <= 180)
        ):
            return Response({"latitude": ["Send a valid latitude and longitude together."]}, status=400)
        if not 0 < radius <= MAX_RADIUS_KM:
            return Response({"radius_km": [f"Choose a radius from 1 to {MAX_RADIUS_KM} km."]}, status=400)
        admin1, admin2 = params.get("admin1"), params.get("admin2")
        # isdecimal, not isdigit: "²" is a digit that int() refuses (a 500).
        if (admin1 and not admin1.isdecimal()) or (admin2 and not admin2.isdecimal()):
            return Response({"admin1": ["Choose a province / state (and optionally a district) by id."]}, status=400)
        if lat is None and not admin1:
            admin1 = str(request.user.admin1_id) if request.user.admin1_id else None
            admin2 = str(request.user.admin2_id) if request.user.admin2_id else None
            if admin1 is None:
                return Response(
                    {
                        "detail": "Share your location or choose your province / district to find camps near you.",
                        "code": "area_required",
                    },
                    status=status.HTTP_400_BAD_REQUEST,
                )
        with bypass_rls():
            queryset = services.camp_filter_upcoming(
                HealthCamp.objects.filter(ngo__status=Ngo.STATUS_VERIFIED).select_related("ngo", "admin1", "admin2")
            )
            if lat is not None and lng is not None:
                # A bounding box first (1 degree of latitude is ~111 km), then
                # the exact distance for what is inside it.
                span = Decimal(str(radius / 111.0 + 0.01))
                queryset = queryset.filter(latitude__isnull=False, latitude__range=(lat - span, lat + span))
                rows: list[tuple[float | None, HealthCamp]] = []
                for camp in queryset:
                    distance = services.distance_km(lat, lng, camp.latitude, camp.longitude)
                    if distance <= radius:
                        rows.append((distance, camp))
                rows.sort(key=lambda pair: (pair[0], pair[1].starts_at))
            else:
                area = Q(admin1_id=int(admin1))
                if admin2:
                    # Her district, plus province-wide camps with no district.
                    area &= Q(admin2_id=int(admin2)) | Q(admin2__isnull=True)
                rows = [(None, camp) for camp in queryset.filter(area).order_by("starts_at")]
            paginator = DefaultPagination()
            page = paginator.paginate_queryset(rows, request, view=self)
            data = [public_camp_payload(camp, ngo=camp.ngo, distance=distance) for distance, camp in page]
        return paginator.get_paginated_response(data)


# ── Programmes ──────────────────────────────────────────────────────────────


def _progress(programme: Programme) -> dict:
    beneficiaries = Beneficiary.objects.filter(programme=programme)
    active = beneficiaries.filter(exited_at__isnull=True)
    from momcare_platform.modules.pregnancy.bands.models import BandLoan  # noqa: PLC0415

    bands = BandLoan.objects.filter(
        returned_at__isnull=True, application_id__in=active.values("band_application_id")
    ).count()
    camps = HealthCamp.objects.filter(programme=programme).values("status").annotate(n=Count("pk"))
    by_status = {row["status"]: row["n"] for row in camps}
    return {
        "beneficiaries_active": active.count(),
        "beneficiaries_ever": beneficiaries.count(),
        "bands_held": bands,
        "camps_held": by_status.get(HealthCamp.STATUS_COMPLETED, 0),
        "camps_scheduled": by_status.get(HealthCamp.STATUS_SCHEDULED, 0),
    }


class ProgrammeBase(NgoOutreachView):
    def get_permissions(self):
        if self.request.method in ("POST", "PATCH"):
            return [IsAuthenticated(), IsNgoAdmin()]
        return super().get_permissions()

    def programmes(self):
        return self.scope_to_ngo(Programme.objects.all())


class ProgrammeListView(ProgrammeBase):
    """``GET /api/ngo/programmes/`` (``?status=active|closed``); ``POST``
    (NGO admin) creates one."""

    def get(self, request):
        queryset = self.programmes().order_by("-starts_on", "name")
        if request.query_params.get("status") in dict(Programme.STATUS_CHOICES):
            queryset = queryset.filter(status=request.query_params["status"])
        return self.paginate(queryset, lambda p: programme_payload(p, progress=_progress(p)))

    def post(self, request):
        body = ProgrammeSerializer(data=request.data)
        body.is_valid(raise_exception=True)
        data = body.validated_data
        if self.programmes().filter(name__iexact=data["name"].strip(), status=Programme.STATUS_ACTIVE).exists():
            return Response({"name": ["An active programme already has this name."]}, status=409)
        programme = Programme.objects.create(
            ngo_id=request.user.ngo_id, created_by=request.user, **{**data, "name": data["name"].strip()}
        )
        return Response(programme_payload(programme, progress=_progress(programme)), status=201)


class ProgrammeDetailView(ProgrammeBase):
    def get(self, request, programme_id):
        programme = _get(self.programmes(), programme_id)
        if programme is None:
            return Response(PROGRAMME_NOT_FOUND, status=status.HTTP_404_NOT_FOUND)
        return Response(programme_payload(programme, progress=_progress(programme)))

    def patch(self, request, programme_id):
        # Locked: the full save over a concurrent close reopened the programme.
        programme = _get(self.programmes().select_for_update(), programme_id)
        if programme is None:
            return Response(PROGRAMME_NOT_FOUND, status=status.HTTP_404_NOT_FOUND)
        if programme.status != Programme.STATUS_ACTIVE:
            return Response({"detail": "A closed programme cannot be edited.", "code": "closed"}, status=400)
        body = ProgrammeSerializer(data=request.data, partial=True)
        body.is_valid(raise_exception=True)
        for field, value in body.validated_data.items():
            setattr(programme, field, value.strip() if isinstance(value, str) else value)
        if programme.ends_on and programme.ends_on < programme.starts_on:
            return Response({"ends_on": ["The programme must end after it starts."]}, status=400)
        programme.save()
        return Response(programme_payload(programme, progress=_progress(programme)))


class ProgrammeCloseView(ProgrammeBase):
    def post(self, request, programme_id):
        programme = _get(self.programmes(), programme_id)
        if programme is None:
            return Response(PROGRAMME_NOT_FOUND, status=status.HTTP_404_NOT_FOUND)
        try:
            programme = services.close_programme(programme)
        except services.OutreachError as exc:
            return _error(exc)
        return Response(programme_payload(programme, progress=_progress(programme)))


# ── Beneficiaries ───────────────────────────────────────────────────────────


class BeneficiaryBase(NgoOutreachView):
    def beneficiaries(self):
        return self.scope_to_ngo(Beneficiary.objects.all()).select_related(
            "programme", "band_application", "admin1", "admin2"
        )


class BeneficiaryListView(BeneficiaryBase):
    """``GET /api/ngo/beneficiaries/`` -- ``?programme=``, ``?is_active=``,
    ``?eligibility=``. ``POST {programme, band_application, eligibility?,
    eligibility_notes?}`` enrols her from an approved band application."""

    def get(self, request):
        params = request.query_params
        queryset = self.beneficiaries().order_by("-enrolled_at", "-id")
        if params.get("programme"):
            programme = _get(self.scope_to_ngo(Programme.objects.all()), params["programme"])
            queryset = queryset.filter(programme=programme) if programme else queryset.none()
        if params.get("is_active") in ("true", "false"):
            queryset = queryset.filter(exited_at__isnull=params["is_active"] == "true")
        if params.get("eligibility") in dict(Beneficiary.ELIGIBILITY_CHOICES):
            queryset = queryset.filter(eligibility=params["eligibility"])
        # Her consent and the band she holds, read once for the page (each row
        # read both on its own, batch 30).
        paginator = DefaultPagination()
        rows = paginator.paginate_queryset(queryset, request, view=self) or []
        page = beneficiary_page(rows)
        return paginator.get_paginated_response([beneficiary_payload(row, page) for row in rows])

    def post(self, request):
        from momcare_platform.modules.pregnancy.bands.models import BandApplication  # noqa: PLC0415

        body = EnrolSerializer(data=request.data)
        body.is_valid(raise_exception=True)
        data = body.validated_data
        programme = _get(self.scope_to_ngo(Programme.objects.all()), data["programme"])
        if programme is None:
            return Response(PROGRAMME_NOT_FOUND, status=status.HTTP_404_NOT_FOUND)
        application = _get(self.scope_to_ngo(BandApplication.objects.all()), data["band_application"])
        if application is None:
            return Response({"detail": "Band application not found."}, status=status.HTTP_404_NOT_FOUND)
        try:
            beneficiary = services.enrol(
                programme,
                application,
                by=request.user,
                eligibility=data["eligibility"],
                notes=data["eligibility_notes"],
            )
        except services.OutreachError as exc:
            return _error(exc)
        return Response(beneficiary_payload(self.beneficiaries().get(pk=beneficiary.pk)), status=201)


class BeneficiaryDetailView(BeneficiaryBase):
    """``GET``; ``PATCH {eligibility?, eligibility_notes?}``."""

    def get(self, request, beneficiary_id):
        beneficiary = _get(self.beneficiaries(), beneficiary_id)
        if beneficiary is None:
            return Response(BENEFICIARY_NOT_FOUND, status=status.HTTP_404_NOT_FOUND)
        return Response(beneficiary_payload(beneficiary))

    def patch(self, request, beneficiary_id):
        # Locked, and only her own fields saved: the full save over a concurrent
        # exit wrote exited_at back to NULL.
        beneficiary = _get(self.beneficiaries().select_for_update(of=("self",)), beneficiary_id)
        if beneficiary is None:
            return Response(BENEFICIARY_NOT_FOUND, status=status.HTTP_404_NOT_FOUND)
        body = BeneficiaryUpdateSerializer(data=request.data, partial=True)
        body.is_valid(raise_exception=True)
        for field, value in body.validated_data.items():
            setattr(beneficiary, field, value.strip() if isinstance(value, str) else value)
        beneficiary.save(update_fields=[*body.validated_data, "updated_at"])
        return Response(beneficiary_payload(beneficiary))


class BeneficiaryExitView(BeneficiaryBase):
    """``POST /api/ngo/beneficiaries/{id}/exit/ {reason?}`` -- she leaves the
    programme (kept, never deleted)."""

    def post(self, request, beneficiary_id):
        beneficiary = _get(self.beneficiaries(), beneficiary_id)
        if beneficiary is None:
            return Response(BENEFICIARY_NOT_FOUND, status=status.HTTP_404_NOT_FOUND)
        body = ReasonSerializer(data=request.data)
        body.is_valid(raise_exception=True)
        try:
            services.exit_beneficiary(beneficiary, reason=body.validated_data["reason"])
        except services.OutreachError as exc:
            return _error(exc)
        return Response(beneficiary_payload(self.beneficiaries().get(pk=beneficiary.pk)))


# ── Reports ─────────────────────────────────────────────────────────────────


def _period_params(params):
    """``(from, to)`` dates from the query string. A date in the right shape
    but impossible (2026-13-01) makes ``parse_date`` raise rather than answer
    None: both are the same 400 (Phase 22; it was a 500 before)."""
    dates = []
    for key in ("from", "to"):
        raw = params.get(key) or ""
        try:
            value = parse_date(raw) if raw else None
        except ValueError:
            value = None
        if raw and value is None:
            raise services.OutreachError("Use dates like 2026-11-30.", field=key)
        if value is not None and not date(1900, 1, 1) <= value <= date(2100, 12, 31):
            # 9999-12-31 overflowed the day after it (a 500); 0001-01-05 the 30 days before it.
            raise services.OutreachError("Use a date between 1900 and 2100.", field=key)
        dates.append(value)
    return dates[0], dates[1]


class ReportBase(NgoOutreachView):
    def report(self, request):
        start, end = _period_params(request.query_params)
        return services.build_report(request.user.ngo_id, start=start, end=end)


class ReportView(ReportBase):
    """``GET /api/ngo/reports/?from=YYYY-MM-DD&to=YYYY-MM-DD`` (default the
    last 30 days; at most 366) -- de-identified aggregates only."""

    def get(self, request):
        try:
            return Response(self.report(request))
        except services.OutreachError as exc:
            return _error(exc)


class ReportExportView(ReportBase):
    """``GET /api/ngo/reports/export/?from=&to=`` -- the same report as CSV
    (``section,metric,value``), small cells suppressed."""

    def get(self, request):
        try:
            report = self.report(request)
        except services.OutreachError as exc:
            return _error(exc)
        buffer = io.StringIO()
        writer = csv.writer(buffer)
        writer.writerow(["section", "metric", "value"])
        for row in services.report_rows(report):
            # Area names come from the geo tables; guard against a value a
            # spreadsheet would read as a formula all the same.
            writer.writerow([cell if not str(cell).startswith(("=", "+", "-", "@")) else f"'{cell}" for cell in row])
        response = HttpResponse(buffer.getvalue(), content_type="text/csv; charset=utf-8")
        name = f"momcare-ngo-report-{report['period']['from']}-to-{report['period']['to']}.csv"
        response["Content-Disposition"] = f'attachment; filename="{name}"'
        return response


# ── The donor and impact report (Phase 22, design N6) ──────────────────────


class ImpactReportBase(NgoOutreachView):
    def impact(self, request):
        from momcare_platform.modules.pregnancy.outreach import impact  # noqa: PLC0415

        params = request.query_params
        start, end = _period_params(params)
        return impact.build_impact(request.user.ngo_id, start=start, end=end, programme_id=params.get("programme"))


class ImpactReportView(ImpactReportBase):
    """``GET /api/ngo/reports/impact/?from=&to=&programme=`` (default the last
    30 days; at most 366) -- the donor report: de-identified counts (1-4 shown
    as "<5"), SDG 3.1 as context with its two indicators ``not_computable``,
    each section naming its scope (``ngo`` or ``programme``)."""

    def get(self, request):
        try:
            return Response(self.impact(request))
        except services.OutreachError as exc:
            return _error(exc)


class ImpactReportExportView(ImpactReportBase):
    """``GET /api/ngo/reports/impact/export/?format=pdf|csv&from=&to=&programme=``
    -- the same report as a file, built in the request (like the CSV export).
    PDF: English, DejaVu Sans (``core/common/pdf.py``)."""

    def perform_content_negotiation(self, request, force=False):
        # ``?format=pdf|csv`` names the file to build, not one of DRF's
        # renderers (DRF would otherwise answer 404 for an unknown format);
        # errors still answer JSON.
        from rest_framework.renderers import JSONRenderer  # noqa: PLC0415

        renderer = JSONRenderer()
        return renderer, renderer.media_type

    def get(self, request):
        from momcare_platform.modules.pregnancy.outreach import impact  # noqa: PLC0415

        kind = request.query_params.get("format") or "pdf"
        if kind not in ("pdf", "csv"):
            return Response({"format": ["Choose pdf or csv."]}, status=status.HTTP_400_BAD_REQUEST)
        try:
            report = self.impact(request)
        except services.OutreachError as exc:
            return _error(exc)
        name = f"momcare-impact-{report['period']['from']}-to-{report['period']['to']}"
        if kind == "csv":
            buffer = io.StringIO()
            writer = csv.writer(buffer)
            writer.writerow(["section", "measure", "value"])
            for row in impact.rows(report):
                # Survey titles and item names are the NGO's own text: never a
                # formula in a spreadsheet.
                writer.writerow(
                    [cell if not str(cell).startswith(("=", "+", "-", "@")) else f"'{cell}" for cell in row]
                )
            response = HttpResponse(buffer.getvalue(), content_type="text/csv; charset=utf-8")
            response["Content-Disposition"] = f'attachment; filename="{name}.csv"'
            return response
        response = HttpResponse(impact.render_pdf(report), content_type="application/pdf")
        response["Content-Disposition"] = f'attachment; filename="{name}.pdf"'
        return response
