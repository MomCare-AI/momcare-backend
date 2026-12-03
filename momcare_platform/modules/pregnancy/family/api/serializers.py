"""Input checks for family access (Phase 19). Strict: unknown keys are a 400."""

from __future__ import annotations

from rest_framework import serializers

from momcare_platform.core.common.validators import ValidatedFieldsMixin
from momcare_platform.modules.pregnancy.family.models import SCOPES
from momcare_platform.modules.pregnancy.visits.api.serializers import StrictSerializer


class _ScopesField(serializers.ListField):
    def __init__(self, **kwargs):
        super().__init__(
            child=serializers.ChoiceField(choices=SCOPES), allow_empty=False, max_length=len(SCOPES), **kwargs
        )


class InviteSerializer(ValidatedFieldsMixin, StrictSerializer):
    field_rules = {"name": "person_name", "relation": "person_name", "email": "email"}

    name = serializers.CharField(required=False, allow_blank=True, max_length=100)
    relation = serializers.CharField(required=False, allow_blank=True, max_length=50)
    email = serializers.EmailField(required=False, allow_blank=True, max_length=254)
    emergency_contact = serializers.UUIDField(required=False, allow_null=True)
    scopes = _ScopesField()
    family_access_consent = serializers.BooleanField(required=False, default=False)
    consent_text_version = serializers.CharField(required=False, allow_blank=True, max_length=32)

    def validate_consent_text_version(self, value):
        from momcare_platform.core.patients.consents import text_versions  # noqa: PLC0415

        if value and value not in text_versions("family_access"):
            raise serializers.ValidationError(
                f"Unknown text version. Known: {', '.join(text_versions('family_access'))}."
            )
        return value


class UpdateSerializer(ValidatedFieldsMixin, StrictSerializer):
    field_rules = {"name": "person_name", "relation": "person_name"}

    name = serializers.CharField(required=False, max_length=100)
    relation = serializers.CharField(required=False, max_length=50)
    scopes = _ScopesField(required=False)


class InvitationLinkSerializer(StrictSerializer):
    invitation = serializers.UUIDField()
    token = serializers.CharField(max_length=200)


class AcceptSerializer(InvitationLinkSerializer):
    new_password = serializers.CharField(required=False, allow_blank=True, write_only=True, trim_whitespace=False)
