from django.apps import AppConfig


class SymptomsConfig(AppConfig):
    default_auto_field = "django.db.models.BigAutoField"
    name = "momcare_platform.modules.pregnancy.symptoms"
    label = "symptoms"
    verbose_name = "Symptom and danger-sign reports"

    def ready(self) -> None:
        # Phase 20: the danger-sign labels and advice are overridable wording
        # (codes, severities and sources stay locked in catalogue.py).
        from momcare_platform.modules.pregnancy.symptoms.content import register_kinds  # noqa: PLC0415

        register_kinds()
