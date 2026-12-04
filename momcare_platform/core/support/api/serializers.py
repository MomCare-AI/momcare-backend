"""Input checks for the support desk and announcements (Phase 20).

Outputs are built field by field in ``views.py`` (what leaves the server is
written down where it is built): the tenant's view of a ticket never carries
an internal note, the assignee's name or the platform admins' accounts."""

from __future__ import annotations

import re

from django.utils import timezone
from rest_framework import serializers

from momcare_platform.core.support.models import PORTAL_CHOICES, Announcement, SupportTicket

BODY_MAX = 5000
_HTML = re.compile(r"<\s*[a-zA-Z/!?]")
NO_PATIENT_DETAILS = (
    "Never put patient details in a support request: no names, ID numbers, MRNs, phone numbers or dates of birth. "
    "The MomCare team cannot see patient records and never asks for them."
)


class Strict(serializers.Serializer):
    """Refuses fields it does not know (a typo is a 400, not silently ignored)."""

    def validate(self, attrs):
        unknown = sorted(set(getattr(self, "initial_data", {}) or {}) - set(self.fields))
        if unknown:
            raise serializers.ValidationError({name: ["Unknown field."] for name in unknown})
        return attrs


def _plain(value: str) -> str:
    value = value.strip()
    if _HTML.search(value):
        raise serializers.ValidationError("Plain text only (no HTML).")
    return value


class TicketCreateSerializer(Strict):
    subject = serializers.CharField(max_length=150)
    category = serializers.ChoiceField(choices=SupportTicket.CATEGORY_CHOICES)
    priority = serializers.ChoiceField(choices=SupportTicket.PRIORITY_CHOICES, default=SupportTicket.PRIORITY_NORMAL)
    body = serializers.CharField(max_length=BODY_MAX)
    # The requester's own confirmation, on every new request (design A5).
    confirm_no_patient_details = serializers.BooleanField()

    def validate_confirm_no_patient_details(self, value):
        if value is not True:
            raise serializers.ValidationError(NO_PATIENT_DETAILS)
        return value

    def validate_subject(self, value):
        value = value.strip()
        if "\n" in value:
            raise serializers.ValidationError("One line only.")
        return value


class MessageSerializer(Strict):
    body = serializers.CharField(max_length=BODY_MAX)


class ConsoleMessageSerializer(Strict):
    body = serializers.CharField(max_length=BODY_MAX)
    is_internal = serializers.BooleanField(default=False)
    status = serializers.ChoiceField(choices=SupportTicket.STATUS_CHOICES, required=False)

    def validate(self, attrs):
        attrs = super().validate(attrs)
        if attrs.get("is_internal") and attrs.get("status"):
            raise serializers.ValidationError({"status": ["An internal note does not change the status."]})
        return attrs


class StatusSerializer(Strict):
    status = serializers.ChoiceField(choices=SupportTicket.STATUS_CHOICES)
    note = serializers.CharField(max_length=500, required=False, allow_blank=True, default="")


class AssignSerializer(Strict):
    assigned_to = serializers.UUIDField(allow_null=True)


class RedactSerializer(Strict):
    message_id = serializers.UUIDField(required=False, allow_null=True)
    reason = serializers.CharField(max_length=500)


class AnnouncementInputSerializer(Strict):
    title = serializers.CharField(max_length=120)
    body = serializers.CharField(max_length=2000)
    severity = serializers.ChoiceField(choices=Announcement.SEVERITY_CHOICES, default=Announcement.SEVERITY_INFO)
    audience_portals = serializers.ListField(
        child=serializers.ChoiceField(choices=PORTAL_CHOICES), min_length=1, max_length=6
    )
    audience_roles = serializers.ListField(child=serializers.CharField(max_length=30), default=list, max_length=12)
    organization_ids = serializers.ListField(child=serializers.UUIDField(), default=list, max_length=200)
    ngo_ids = serializers.ListField(child=serializers.UUIDField(), default=list, max_length=200)
    starts_at = serializers.DateTimeField(required=False, allow_null=True)
    ends_at = serializers.DateTimeField(required=False, allow_null=True)

    def validate_title(self, value):
        return _plain(value)

    def validate_body(self, value):
        return _plain(value)

    def validate(self, attrs):
        from momcare_platform.core.ngo.models import Ngo  # noqa: PLC0415
        from momcare_platform.core.organization.models import Organization  # noqa: PLC0415
        from momcare_platform.core.users.portals import PORTAL_BY_ROLE  # noqa: PLC0415

        attrs = super().validate(attrs)
        current = self.instance

        def value(name, default=None):
            if name in attrs:
                return attrs[name]
            return getattr(current, name) if current is not None else default

        portals = set(value("audience_portals", []))
        errors: dict[str, list[str]] = {}
        for role in value("audience_roles", []) or []:
            if PORTAL_BY_ROLE.get(role) not in portals:
                errors.setdefault("audience_roles", []).append(f"'{role}' is not a role of the chosen portals.")
        org_ids = [str(i) for i in value("organization_ids", []) or []]
        ngo_ids = [str(i) for i in value("ngo_ids", []) or []]
        if org_ids:
            if not portals & {"hospital", "patient_app"}:
                errors.setdefault("organization_ids", []).append("Hospitals need the hospital or patient app portal.")
            elif Organization.objects.filter(pk__in=org_ids).count() != len(set(org_ids)):
                errors.setdefault("organization_ids", []).append("Unknown hospital id.")
        if ngo_ids:
            if not portals & {"ngo", "ngo_field_app"}:
                errors.setdefault("ngo_ids", []).append("NGOs need the NGO portal or the NGO field app.")
            elif Ngo.objects.filter(pk__in=ngo_ids).count() != len(set(ngo_ids)):
                errors.setdefault("ngo_ids", []).append("Unknown NGO id.")
        starts, ends = value("starts_at"), value("ends_at")
        if starts and ends and ends <= starts:
            errors.setdefault("ends_at", []).append("Must be after starts_at.")
        if ends and ends <= timezone.now():
            errors.setdefault("ends_at", []).append("Must be in the future.")
        if errors:
            raise serializers.ValidationError(errors)
        for name in ("organization_ids", "ngo_ids"):
            if name in attrs:
                attrs[name] = sorted({str(i) for i in attrs[name]})
        return attrs
