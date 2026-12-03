from django.apps import AppConfig


class ClinicalTasksConfig(AppConfig):
    default_auto_field = "django.db.models.BigAutoField"
    name = "momcare_platform.modules.pregnancy.clinical_tasks"
    label = "clinical_tasks"
    verbose_name = "Clinician tasks and shift handovers"
