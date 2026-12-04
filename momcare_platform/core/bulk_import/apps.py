from django.apps import AppConfig


class BulkImportConfig(AppConfig):
    default_auto_field = "django.db.models.BigAutoField"
    name = "momcare_platform.core.bulk_import"
    label = "bulk_import"
    verbose_name = "Bulk onboarding by CSV"
