from django.apps import AppConfig


class SymptomsConfig(AppConfig):
    default_auto_field = "django.db.models.BigAutoField"
    name = "momcare_platform.modules.pregnancy.symptoms"
    label = "symptoms"
    verbose_name = "Symptom and danger-sign reports"
