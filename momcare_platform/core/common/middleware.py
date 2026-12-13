"""AuditLogMiddleware — HIPAA-essential PHI access logging.

Records one ``AuditLog`` row per request to a PHI-touching endpoint
(``/api/patients``, ``/api/alerts``, ``/api/pregnancies`` — extend
``_PHI_PREFIXES`` as feature modules add their own PHI-bearing endpoints). Writes are synchronous (a single cheap
insert) and best-effort — logging must never break a request.

Note: user attribution relies on ``request.user``. Session-authenticated
requests (admin, Swagger) are captured accurately; refining token-auth
attribution can be layered on later without changing this contract.
"""

from __future__ import annotations

import logging
import time
import uuid
from collections.abc import Callable
from typing import TYPE_CHECKING, cast

from django.conf import settings
from django.http import HttpRequest, HttpResponse
from django.urls import Resolver404, resolve
from django.utils.cache import add_never_cache_headers

from momcare_platform.core.common.request_logging import request_id_ctx, user_id_ctx

if TYPE_CHECKING:
    from momcare_platform.core.users.models import User

logger = logging.getLogger(__name__)
# Phase 13: its own name, so it can be routed or alerted on separately.
slow_logger = logging.getLogger("momcare_platform.slow_requests")

# Path prefixes considered PHI-touching.
# Alerts and readings carry patient names and clinical findings, so reading
# them is access to PHI exactly as reading the record is.
#
# Phase 1 added every other route that returns or changes a patient's data:
# care plans and their preferences, monitoring sessions/notes and statuses
# reached by their own id, the hospital's join-request queue, bulk risk review,
# devices (they name their wearer), and the patient's own my-* routes (her
# profile and requests; her readings/risk/care plan under /api/pregnancies and
# /api/my-care-plans).
_PHI_PREFIXES = (
    "/api/patients",
    "/api/alerts",
    "/api/pregnancies",
    "/api/care-plans",
    "/api/care-plan-preferences",
    "/api/monitoring-sessions",
    "/api/monitoring-notes",
    "/api/patient-statuses",
    "/api/patient-requests",
    "/api/risk",
    "/api/devices",
    "/api/my-profile",
    "/api/my-requests",
    "/api/my-care-plans",
    # Phase 6: documents, OCR results (they carry her identity and lab values),
    # lab reviews and results. Document downloads are audited by the download
    # view itself (core/media/links.py), which is outside /api.
    "/api/documents",
    "/api/document-extractions",
    "/api/lab-reviews",
    "/api/lab-results",
    "/api/my-documents",
    "/api/my-lab-results",
    # Phase 11: a transfer names her and its acceptance moves her record.
    "/api/patient-transfers",
    "/api/transferred-patients",
    # Phase 12: reports are aggregates, but the patient-list export names every
    # patient, and asking for or fetching any export is worth a trail.
    "/api/reports",
    # Phase 13: her data export (her whole record) and account closures (they
    # name the account and close it).
    "/api/my-data-export",
    "/api/my-account",
    "/api/account-closures",
    "/api/platform-admin/account-closures",
    # Phase 16 (added in Phase 17: the visit detail route sits outside
    # /api/pregnancies) and Phase 17: her visits and schedule, tasks and
    # handovers name patients and carry clinical facts.
    "/api/visits",
    "/api/my-visits",
    "/api/my-anc-schedule",
    "/api/tasks",
    "/api/handovers",
    # Phase 18: her birth record, screenings (her most sensitive answers) and
    # printouts reached outside /api/pregnancies.
    "/api/my-birth-record",
    "/api/mental-health-screenings",
    "/api/my-mental-health-screenings",
    "/api/printouts",
    "/api/my-printouts",
    # Phase 19: her movement log, contractions, birth plan and family grants;
    # and every family read of her views (who looked at her pregnancy, when).
    "/api/my-fetal-movements",
    "/api/my-contractions",
    "/api/my-birth-plan",
    "/api/my-family-access",
    "/api/family",
)

API_V1_PREFIX = "/api/v1/"


def canonical_api_path(path: str) -> str:
    """``/api/v1/patients/`` -> ``/api/patients/`` (Phase 13): the versioned
    alias serves exactly the same views, so it must be audited (and parsed)
    exactly like the unversioned path."""
    return "/api/" + path[len(API_V1_PREFIX) :] if path.startswith(API_V1_PREFIX) else path


_METHOD_TO_ACTION = {
    "GET": "READ",
    "HEAD": "READ",
    "POST": "CREATE",
    "PUT": "UPDATE",
    "PATCH": "UPDATE",
    "DELETE": "DELETE",
}


def _is_resource_id(segment: str) -> bool:
    """True if a URL path segment is a record id — an integer or a UUID PK."""
    if segment.isdigit():
        return True
    try:
        uuid.UUID(segment)
    except ValueError:
        return False
    return True


def _client_ip(request: HttpRequest) -> str | None:
    from momcare_platform.core.common.net import client_ip  # noqa: PLC0415

    return client_ip(request)


class AuditLogMiddleware:
    """Logs access to PHI-touching endpoints."""

    def __init__(self, get_response: Callable[[HttpRequest], HttpResponse]) -> None:
        self.get_response = get_response

    def __call__(self, request: HttpRequest) -> HttpResponse:
        response = self.get_response(request)
        try:
            self._record(request)
        except Exception:  # noqa: BLE001 - auditing must never break the request
            logger.exception("Failed to write audit log for %s", request.path)
        return response

    def _record(self, request: HttpRequest) -> None:
        path = canonical_api_path(request.path)
        if not path.startswith(_PHI_PREFIXES):
            return
        action = _METHOD_TO_ACTION.get(request.method) if request.method else None
        if action is None:
            return

        from django.db import transaction  # noqa: PLC0415

        from momcare_platform.core.common.rls import bypass_rls, set_current_organization  # noqa: PLC0415
        from momcare_platform.core.organization.models import AuditLog  # noqa: PLC0415

        resource, resource_id = self._parse_path(path)
        user = getattr(request, "user", None)
        user = user if (user and user.is_authenticated) else None
        row = {
            "user": user,
            "action": action,
            "resource": resource[:100],
            "resource_id": resource_id[:100],
            "ip_address": _client_ip(request),
            "endpoint": request.path[:255],
        }

        # This runs after the view, when the request's own transaction (and the
        # tenant context SET LOCAL inside it) has already ended -- under the
        # production role, RLS then refused the INSERT and the row was silently
        # lost (logged as an exception, by design never raised). So the row is
        # written in its own transaction, inside the caller's tenant context.
        #
        # A caller with no hospital (a patient before her hospital approves her,
        # a platform admin, an unauthenticated attempt) has no context the
        # policy could match -- it checks the row's user's hospital -- so that
        # one INSERT runs under the bypass. Writing an audit row reads nothing.
        organization_id = getattr(user, "organization_id", None)
        if organization_id is not None:
            with transaction.atomic():
                set_current_organization(organization_id)
                AuditLog.objects.create(**row)
        else:
            with bypass_rls():
                AuditLog.objects.create(**row)

    @staticmethod
    def _parse_path(path: str) -> tuple[str, str]:
        """``/api/patients/<id>/`` -> ("patients", "<id>").

        The id segment may be an integer or a UUID (model PKs are UUIDs).
        """
        parts = [p for p in path.strip("/").split("/") if p]
        if parts and parts[0] == "api":
            parts = parts[1:]
        if not parts:
            return "", ""
        resource_id = ""
        if _is_resource_id(parts[-1]):
            resource_id = parts[-1]
            parts = parts[:-1]
        return "/".join(parts), resource_id


class DisplayTimezoneMiddleware:
    """Activate the logged-in user's timezone so DRF localizes datetimes.

    Authenticates the request with the JWT authenticator itself (DRF resolves
    ``request.user`` only inside the view, too late for middleware). Any failure
    or anonymous request falls through to UTC; the view still enforces real auth.
    Always deactivates in ``finally`` so an activated zone never leaks to the next
    request on a reused worker thread.
    """

    def __init__(self, get_response: Callable[[HttpRequest], HttpResponse]) -> None:
        self.get_response = get_response

    def __call__(self, request: HttpRequest) -> HttpResponse:
        from django.utils import timezone

        from momcare_platform.core.common.timezones import resolve_display_tz

        tz = None
        user_ctx_token = None
        try:
            from rest_framework_simplejwt.authentication import JWTAuthentication

            result = JWTAuthentication().authenticate(request)
            if result is not None:
                # simplejwt's stub types this as the generic AbstractBaseUser,
                # but it's always our own User model at runtime — the one with
                # a UUID `id`, which the base class doesn't declare.
                user = cast("User", result[0])
                tz = resolve_display_tz(user)
                user_ctx_token = user_id_ctx.set(str(user.id))
        except Exception:  # noqa: BLE001 - display tz is best-effort; never break the request
            tz = None

        if tz is not None:
            timezone.activate(tz)
        try:
            return self.get_response(request)
        finally:
            timezone.deactivate()
            if user_ctx_token is not None:
                user_id_ctx.reset(user_ctx_token)


class NoCacheAPIMiddleware:
    """Stop browsers/back-forward cache from replaying stale ``/api/`` responses."""

    def __init__(self, get_response: Callable[[HttpRequest], HttpResponse]) -> None:
        self.get_response = get_response

    def __call__(self, request: HttpRequest) -> HttpResponse:
        response = self.get_response(request)
        if request.path.startswith("/api/") and not response.has_header("Cache-Control"):
            add_never_cache_headers(response)
        return response


class RefuseNulQueryMiddleware:
    """A NUL character in a query parameter (``?status=%00``) reached a
    Postgres filter, which refuses it: a 500 on every list that filters on
    text. No real value holds one, so the request is a 400 before any view."""

    def __init__(self, get_response: Callable[[HttpRequest], HttpResponse]) -> None:
        self.get_response = get_response

    def __call__(self, request: HttpRequest) -> HttpResponse:
        if request.path.startswith("/api/") and any(
            "\x00" in key or any("\x00" in value for value in values) for key, values in request.GET.lists()
        ):
            from django.http import JsonResponse  # noqa: PLC0415

            return JsonResponse({"detail": "A query parameter holds a NUL character."}, status=400)
        return self.get_response(request)


class RequestLoggingMiddleware:
    """One JSON access-log line per request — method, path, status, duration,
    resolved view, client IP. Fires via ``try/finally`` so a request that
    raises still gets logged, with status defaulting to 500.

    Never logs request/response bodies (PHI risk), and logs the **path only**,
    never the query string: ``?search=Ayesha Bibi`` or ``?national_id=…`` is
    patient data, and log lines leave the database's protections behind (they
    are shipped to the platform's log viewer and kept for weeks). The gunicorn
    access log in the Procfile uses the same path-only format (``%(U)s``).

    Must be listed after ``DisplayTimezoneMiddleware`` in ``MIDDLEWARE``: that
    middleware clears ``user_id_ctx`` in its own ``finally``, so this
    middleware must run from a position nested inside it, not outside it.
    """

    def __init__(self, get_response: Callable[[HttpRequest], HttpResponse]) -> None:
        self.get_response = get_response

    def __call__(self, request: HttpRequest) -> HttpResponse:
        request_id = request.headers.get("X-Request-Id") or uuid.uuid4().hex
        token = request_id_ctx.set(request_id)
        start = time.monotonic()
        response: HttpResponse | None = None
        try:
            response = self.get_response(request)
            response["X-Request-Id"] = request_id
            return response
        finally:
            try:
                duration_ms = round((time.monotonic() - start) * 1000)
                status = response.status_code if response is not None else 500
                logger.info(
                    '"%s %s" %s %sms',
                    request.method,
                    request.path,
                    status,
                    duration_ms,
                    extra={
                        "method": request.method,
                        "path": request.path,
                        "status": status,
                        "duration_ms": duration_ms,
                        "ip": _client_ip(request),
                        "view": self._resolve_view(request),
                    },
                )
                # Phase 13: the slow ones again, at WARNING, so a log search
                # (or a Railway log alert) for "slow request" finds them. Path
                # only, like the line above.
                threshold = settings.MOMCARE_SLOW_REQUEST_MS
                if threshold and duration_ms >= threshold:
                    slow_logger.warning(
                        'slow request "%s %s" %s %sms',
                        request.method,
                        request.path,
                        status,
                        duration_ms,
                        extra={
                            "method": request.method,
                            "path": request.path,
                            "status": status,
                            "duration_ms": duration_ms,
                            "view": self._resolve_view(request),
                        },
                    )
            finally:
                request_id_ctx.reset(token)

    @staticmethod
    def _resolve_view(request: HttpRequest) -> str | None:
        try:
            match = resolve(request.path_info)
        except Resolver404:
            return None
        view_class = getattr(match.func, "view_class", None)
        if view_class is not None:
            return f"{view_class.__module__}.{view_class.__qualname__}"
        return f"{match.func.__module__}.{match.func.__qualname__}"


class AdminRLSBypassMiddleware:
    """Lets a signed-in Django admin user see across every hospital.

    Row-level security is scoped by ``OrganizationScopedQuerysetMixin`` at the
    DRF view layer (``core/common/scoping.py``), which the admin site does not
    use — its querysets go straight through the ORM. Without this, a platform
    administrator working in ``/admin/`` would see no rows at all once RLS is
    enforced by a non-bypassing database role, because no per-request
    organization was ever set for that path and nothing else grants access.

    Scoped tightly on purpose: only requests under ``settings.ADMIN_URL``, from
    a signed-in active staff account, plus the admin login form itself (which
    must find the account to check its password). It never touches ``/api/``, so a
    hospital's own requests can never pick up bypass by sharing this
    middleware.
    """

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        from django.conf import settings as dj_settings  # noqa: PLC0415

        admin_url = dj_settings.ADMIN_URL
        admin_prefix = admin_url if admin_url.startswith("/") else f"/{admin_url}"

        if not request.path.startswith(admin_prefix) or getattr(request, "user", None) is None:
            return self.get_response(request)

        from momcare_platform.core.common.rls import bypass_rls  # noqa: PLC0415

        # The signed-in account is looked up under the bypass. A platform
        # administrator belongs to no hospital and no NGO, so the users table's
        # policy hides the row from an ordinary lookup: the session's user came
        # back anonymous and every admin page sent them to the login form (13 Dec
        # 2026). Reading request.user here caches the account for the request.
        with bypass_rls():
            user = request.user
            signed_in_staff = user.is_authenticated and user.is_active and user.is_staff

        # The login form checks an email and password against the same table,
        # so it runs under the bypass too -- it found no administrator and
        # refused every correct password. Nothing else is reachable before
        # sign-in: every other admin view sends an anonymous caller to it.
        is_login = request.path == f"{admin_prefix}login/"

        if signed_in_staff or is_login:
            # bypass_rls() opens its own transaction, so nothing else here does.
            with bypass_rls():
                return self.get_response(request)

        return self.get_response(request)
