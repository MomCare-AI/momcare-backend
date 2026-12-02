from __future__ import annotations

from rest_framework import serializers

from momcare_platform.core.common.people import related_or_none
from momcare_platform.modules.pregnancy.guidance.models import PatientInstruction, PregnancyTip

TEXT_MAX = 2000


class InstructionCreateSerializer(serializers.Serializer):
    category = serializers.ChoiceField(choices=PatientInstruction.CATEGORY_CHOICES)
    text = serializers.CharField(max_length=TEXT_MAX, trim_whitespace=True)

    def validate_text(self, value):
        if len(value.strip()) < 3:
            raise serializers.ValidationError("Write at least a few words.")
        return value


class InstructionSerializer(serializers.ModelSerializer):
    category_display = serializers.CharField(source="get_category_display", read_only=True)
    created_by_name = serializers.SerializerMethodField()
    pregnancy_id = serializers.UUIDField(read_only=True)

    class Meta:
        model = PatientInstruction
        fields = [
            "id",
            "pregnancy_id",
            "category",
            "category_display",
            "text",
            "created_by_name",
            "created_at",
            "read_at",
            "is_active",
            "deactivated_at",
        ]
        read_only_fields = fields

    def get_created_by_name(self, obj) -> str:
        user = related_or_none(obj, "created_by")
        return (user.get_full_name() or user.email) if user else ""


class MyInstructionSerializer(InstructionSerializer):
    class Meta(InstructionSerializer.Meta):
        fields = ["id", "category", "category_display", "text", "created_by_name", "created_at", "read_at"]
        read_only_fields = fields


class TipSerializer(serializers.ModelSerializer):
    class Meta:
        model = PregnancyTip
        fields = [
            "id",
            "week_from",
            "week_to",
            "title_en",
            "title_ur",
            "body_en",
            "body_ur",
            "source_name",
            "source_url",
        ]
        read_only_fields = fields
