from django.apps import AppConfig


class GuidanceConfig(AppConfig):
    default_auto_field = "django.db.models.BigAutoField"
    name = "momcare_platform.modules.pregnancy.guidance"
    label = "guidance"
    verbose_name = "Patient instructions and pregnancy tips"

    def ready(self) -> None:
        # Phase 20: tips and weekly content are overridable content.
        from momcare_platform.modules.pregnancy.guidance.content import register_kinds  # noqa: PLC0415

        register_kinds()
