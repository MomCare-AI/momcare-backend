from __future__ import annotations

from rest_framework import serializers

from momcare_platform.core.notifications.models import Notification, NotificationPreference


class NotificationSerializer(serializers.ModelSerializer):
    """One row of a feed. Read-only: the only writes are mark-read and
    mark-all-read. ``target`` is the deep link (``{kind, id}``, or null);
    ``related_object_id`` is the same id under the name the pre-Phase-7 feed
    used, kept so the live portal's bell keeps working."""

    notification_type_display = serializers.CharField(source="get_notification_type_display", read_only=True)
    target = serializers.SerializerMethodField()

    class Meta:
        model = Notification
        fields = [
            "id",
            "notification_type",
            "notification_type_display",
            "message",
            "target",
            "related_object_id",
            "is_read",
            "read_at",
            "created_at",
        ]
        read_only_fields = fields

    def get_target(self, obj) -> dict | None:
        return obj.target


class NotificationPreferenceSerializer(serializers.ModelSerializer):
    """Staff email choices. ``email_critical_alerts`` is always true: a High
    alert or its escalation is the one email the ladder exists to deliver, so
    sending ``false`` is refused rather than ignored."""

    email_critical_alerts = serializers.BooleanField(required=False, write_only=True)

    class Meta:
        model = NotificationPreference
        fields = ["email_critical_alerts", "email_non_critical", "updated_at"]
        read_only_fields = ["updated_at"]

    def validate_email_critical_alerts(self, value):
        if value is not True:
            raise serializers.ValidationError(
                "Critical alert emails (High alerts and their escalations) cannot be turned off."
            )
        return value

    def to_representation(self, instance):
        data = super().to_representation(instance)
        data["email_critical_alerts"] = True
        return data

    def update(self, instance, validated_data):
        validated_data.pop("email_critical_alerts", None)
        return super().update(instance, validated_data)
