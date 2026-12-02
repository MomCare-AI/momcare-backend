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


class NgoNotificationPreferenceSerializer(serializers.ModelSerializer):
    """An NGO member's own in-app choices (Phase 10B). Only the types in
    ``Notification.MUTABLE_IN_APP_TYPES`` can be muted; emergency requests
    and updates always arrive -- the point of them is that somebody is told."""

    muted_in_app_types = serializers.ListField(child=serializers.CharField(max_length=50), required=False)
    mutable_types = serializers.SerializerMethodField()

    class Meta:
        model = NotificationPreference
        fields = ["muted_in_app_types", "mutable_types", "updated_at"]
        read_only_fields = ["mutable_types", "updated_at"]

    def get_mutable_types(self, obj) -> list[dict]:
        labels = dict(Notification.TYPE_CHOICES)
        return [{"type": t, "label": labels[t]} for t in Notification.MUTABLE_IN_APP_TYPES]

    def validate_muted_in_app_types(self, value):
        refused = [t for t in value if t not in Notification.MUTABLE_IN_APP_TYPES]
        if refused:
            raise serializers.ValidationError(
                f"These cannot be muted: {', '.join(sorted(set(refused)))}. "
                f"Only {', '.join(Notification.MUTABLE_IN_APP_TYPES)} can."
            )
        return sorted(set(value))
