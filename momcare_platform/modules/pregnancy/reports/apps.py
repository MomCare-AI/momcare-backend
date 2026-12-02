from django.apps import AppConfig


class ReportsConfig(AppConfig):
    default_auto_field = "django.db.models.BigAutoField"
    name = "momcare_platform.modules.pregnancy.reports"
    label = "reports"
    verbose_name = "Hospital reports, exports and population insight"
