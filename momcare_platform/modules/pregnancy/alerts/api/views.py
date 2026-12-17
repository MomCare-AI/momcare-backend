"""Alert endpoints.

Scoped like everything else: an alert is reached through its pregnancy's
hospital, so another tenant's alert resolves to nothing rather than being found
and then refused.
"""

from django.core.exceptions import ValidationError as DjangoValidationError
from django.db.models import Case, F, IntegerField, Value, When
from rest_framework import serializers, status
from rest_framework.permissions import AllowAny, IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView

from momcare_platform.core.common.pagination import DefaultPagination
from momcare_platform.core.common.permissions import IsClinician, IsHospitalStaff, IsPatient
from momcare_platform.core.common.rls import bypass_rls
from momcare_platform.core.common.scoping import (
    OrganizationScopedQuerysetMixin,
    scope_to_assigned_staff,
)
from momcare_platform.core.common.throttling import AUTH_THROTTLES
from momcare_platform.core.notifications import outbox
from momcare_platform.modules.pregnancy.alerts.api.serializers import (
    AlertDetailSerializer,
    AlertSerializer,
    MyAlertSerializer,
    ResolveSerializer,
)
from momcare_platform.modules.pregnancy.alerts.models import Alert, AlertEvent
from momcare_platform.modules.pregnancy.alerts.services import acknowledge_alert, resolve_alert

NO_HOSPITAL = {"detail": "This account is not attached to a hospital."}

# Same canonical encoding as the trained model everywhere in this project:
# Low=0, Medium=1, High=2. Severity first, then oldest first inside a level:
# the alert that has waited longest at the worst level is the one somebody
# should open — which means sorting on the *negative* of this number, since
# a queue needs the worst case first.
SEVERITY_ORDER = {"low": 0, "medium": 1, "high": 2}


class AlertScopedView(OrganizationScopedQuerysetMixin, APIView):
    permission_classes = [IsAuthenticated, IsHospitalStaff]
    organization_lookup = "pregnancy__patient__location__organization"

    def hospital_or_error(self, request):
        org = request.user.organization
        if org is None:
            return None, Response(NO_HOSPITAL, status=status.HTTP_404_NOT_FOUND)
        return org, None

    def alerts(self):
        from momcare_platform.modules.pregnancy.emergencies.services import open_case_exists  # noqa: PLC0415

        return (
            self.scope_to_organization(Alert.objects.all())
            .select_related(
                "pregnancy__patient",
                "pregnancy__provider__user",
                # Phase 18: the gestational age shown is frozen at a recorded birth.
                "pregnancy__birth_record",
                "assessment",
                "acknowledged_by",
            )
            # Phase 10B: one subquery for ambulance_suggested, not one per row.
            .annotate(has_open_emergency=open_case_exists())
        )

    def get_alert_or_404(self, alert_id):
        try:
            return self.alerts().get(pk=alert_id), None
        except Alert.DoesNotExist, DjangoValidationError, ValueError:
            return None, Response(
                {"detail": "Alert not found."},
                status=status.HTTP_404_NOT_FOUND,
            )


class AlertListView(AlertScopedView):
    """This hospital's alerts.

    Defaults to the live ones. Resolved alerts are still readable — the record
    of what happened is the point of keeping them — but they are asked for
    explicitly rather than crowding the list somebody is working from.
    """

    def _scope_to_assigned(self, queryset, request):
        """``?assigned_to=me`` on an Alert queryset — see
        ``scope_to_assigned_staff``'s own docstring (core/common/scoping.py)
        for the shared semantics this delegates to. Alert visibility follows
        assignment, not location — see the master plan's own §16 reasoning:
        a nurse legitimately needs to see an alert for a patient outside
        their usual ward if they're on that patient's care team.
        """
        return scope_to_assigned_staff(queryset, request, path_prefix="pregnancy__")

    def get(self, request):
        _, error = self.hospital_or_error(request)
        if error:
            return error

        requested = request.query_params.get("status", "live")
        queryset = self._scope_to_assigned(self.alerts(), request)
        # The badge's count, before the list's status/source filters (review
        # batch 49): "Resolved" read 0 unanswered and "Symptom" only its own.
        unanswered = queryset.filter(status=Alert.STATUS_OPEN)
        if requested == "live":
            queryset = queryset.filter(status__in=Alert.LIVE_STATUSES)
        elif requested in dict(Alert.STATUS_CHOICES):
            queryset = queryset.filter(status=requested)
        # Phase 3 (D19): vitals / symptom / lab / sos. Unknown values are ignored
        # like an unknown status, so an old client is never refused.
        source = request.query_params.get("source")
        if source in dict(Alert.SOURCE_CHOICES):
            queryset = queryset.filter(source=source)

        # Ordered and paginated in the database (Phase 2): the list used to be
        # sorted in Python, which loaded every alert the hospital ever raised
        # to render one page of 25.
        severity = Case(
            *[When(level=level, then=Value(rank)) for level, rank in SEVERITY_ORDER.items()],
            default=Value(0),
            output_field=IntegerField(),
        )
        if requested == Alert.STATUS_RESOLVED:
            # Review batch 41: a history reads newest first. Severity-then-oldest
            # put the hospital's 25 oldest High alerts on the first page, so a
            # resolution made today never appeared.
            ordered = queryset.order_by(F("resolved_at").desc(nulls_last=True), "-raised_at", "id")
        else:
            ordered = queryset.annotate(_severity=severity).order_by("-_severity", "raised_at", "id")

        paginator = DefaultPagination()
        page = paginator.paginate_queryset(ordered, request, view=self)
        body = paginator.get_paginated_response(AlertSerializer(page, many=True).data)
        # The unanswered count drives the notification badge. Derived here so
        # the portal never has to fetch the whole list to render a number.
        body.data["unacknowledged"] = unanswered.count()
        return body


class AlertDetailView(AlertScopedView):
    def get(self, request, alert_id):
        _, error = self.hospital_or_error(request)
        if error:
            return error
        alert, missing = self.get_alert_or_404(alert_id)
        if missing:
            return missing
        return Response(AlertDetailSerializer(alert).data)


class AlertAcknowledgeView(AlertScopedView):
    """Record that a named person has seen this. Stops the escalation clock.

    Clinicians only. Stopping the clock is a clinical act: the ladder climbs
    *towards* the hospital administrator precisely because nobody nearer has
    answered, so letting the administrator acknowledge would let the ladder be
    ended by the person it was escalating to, with no clinical judgement made
    and the record saying otherwise.
    """

    permission_classes = [IsAuthenticated, IsClinician]

    def post(self, request, alert_id):
        _, error = self.hospital_or_error(request)
        if error:
            return error
        alert, missing = self.get_alert_or_404(alert_id)
        if missing:
            return missing

        if alert.status == Alert.STATUS_RESOLVED:
            return Response(
                {"detail": "This alert is already closed."},
                status=status.HTTP_400_BAD_REQUEST,
            )

        return Response(AlertDetailSerializer(acknowledge_alert(alert, request.user)).data)


class AlertResolveView(AlertScopedView):
    """Close the episode. Separate from acknowledging on purpose: seeing an
    alert and finishing with the patient are different claims.

    Clinicians only, for the same reason and one more. "Recovered" and "handled"
    are statements about a patient, not about paperwork. And an alert nobody
    ever answered is evidence about how this hospital is covered — an
    administrator who could close it would be tidying away the one signal that
    should prompt them to fix the rota.
    """

    permission_classes = [IsAuthenticated, IsClinician]

    def post(self, request, alert_id):
        _, error = self.hospital_or_error(request)
        if error:
            return error
        alert, missing = self.get_alert_or_404(alert_id)
        if missing:
            return missing

        if not alert.is_live:
            return Response(
                {"detail": "This alert is already closed."},
                status=status.HTTP_400_BAD_REQUEST,
            )

        serializer = ResolveSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        resolved = resolve_alert(alert, request.user, serializer.validated_data["resolution"])
        return Response(AlertDetailSerializer(resolved).data)


# ── Her alert history (mobile, MC-012) ───────────────────────────────────────


class MyAlertListView(OrganizationScopedQuerysetMixin, APIView):
    """GET /api/my-alerts/ -- her own alerts, newest first: when, the reason in
    plain words, and where it stands. Never staff notes, who was told, the tier
    or the rule internals (``MyAlertSerializer``).

    Scoped twice: to her hospital (mixin + RLS, from her token) and to her own
    record (``pregnancy__patient__user``). Before enrolment there is nothing.
    ``?status=live|open|acknowledged|resolved`` narrows it."""

    permission_classes = [IsAuthenticated, IsPatient]
    organization_lookup = "pregnancy__patient__location__organization"

    def get(self, request):
        queryset = self.scope_to_organization(Alert.objects.all()).filter(pregnancy__patient__user=request.user)
        requested = request.query_params.get("status")
        if requested == "live":
            queryset = queryset.filter(status__in=Alert.LIVE_STATUSES)
        elif requested in dict(Alert.STATUS_CHOICES):
            queryset = queryset.filter(status=requested)
        queryset = queryset.select_related("assessment").order_by("-raised_at", "id")
        paginator = DefaultPagination()
        page = paginator.paginate_queryset(queryset, request, view=self)
        return paginator.get_paginated_response(MyAlertSerializer(page, many=True).data)


# ── The family "I am with her" link (public, Phase 7) ────────────────────────

PRESENCE_ANSWERS = {
    outbox.PRESENCE_USED: (status.HTTP_409_CONFLICT, "This link has already been used. Thank you."),
    outbox.PRESENCE_EXPIRED: (status.HTTP_410_GONE, "This link has expired. Please contact her care team directly."),
    outbox.PRESENCE_INVALID: (status.HTTP_404_NOT_FOUND, "This link is not valid."),
}


class PresenceSerializer(serializers.Serializer):
    token = serializers.CharField(max_length=500)


class AcknowledgePresenceView(APIView):
    """The one-time link in a family alert email (no sign-in).

    ``GET ?token=`` only looks: it says whether the link can still be used and
    whose it is (her first name, the hospital), so the page can ask "Are you
    with her?". It never uses the link -- mail scanners and link previews open
    links on their own, and a GET that used it would burn it before the family
    member ever saw it. ``POST {token}`` uses it, once: an ``AlertEvent``
    ("family member with her") on the alert, in the same transaction as the
    mark that makes a second use fail (409). Expired (24 h by default) is 410;
    anything else is 404 (an unknown token reveals nothing).
    """

    authentication_classes: list = []
    permission_classes = [AllowAny]
    throttle_classes = AUTH_THROTTLES
    throttle_scope = "auth_sensitive"

    def _payload(self, row, state: str) -> dict:
        body: dict = {"status": state}
        if row is not None and state == outbox.PRESENCE_VALID:
            with bypass_rls():
                alert = (
                    Alert.objects.select_related("pregnancy__patient__organization").filter(pk=row.target_id).first()
                )
            if alert is not None:
                body["patient_first_name"] = alert.pregnancy.patient.first_name
                body["hospital_name"] = alert.pregnancy.patient.organization.name
            if row.recipient_contact is not None:
                body["contact_name"] = row.recipient_contact.name
        return body

    def get(self, request):
        row, state = outbox.check_presence_token(request.query_params.get("token", ""))
        if state != outbox.PRESENCE_VALID:
            code, message = PRESENCE_ANSWERS[state]
            return Response({"status": state, "detail": message}, status=code)
        return Response(self._payload(row, state))

    def post(self, request):
        serializer = PresenceSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)

        def record(row) -> None:
            contact = row.recipient_contact
            who = row.recipient_label or (contact.name if contact else "A family member")
            AlertEvent.objects.create(
                alert_id=row.target_id,
                kind=AlertEvent.KIND_FAMILY_PRESENT,
                detail=f"{who} confirmed they are with her (from the family alert email)."[:255],
            )

        row, state = outbox.claim_presence(serializer.validated_data["token"], on_claim=record)
        if state != outbox.PRESENCE_VALID:
            code, message = PRESENCE_ANSWERS[state]
            return Response({"status": state, "detail": message}, status=code)
        return Response(
            {
                "status": "confirmed",
                "detail": "Thank you. Her care team can see that you are with her.",
                "confirmed_at": row.presence_confirmed_at if row is not None else None,
            }
        )
