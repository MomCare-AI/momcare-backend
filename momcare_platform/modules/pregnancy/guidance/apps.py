from django.apps import AppConfig


class GuidanceConfig(AppConfig):
    default_auto_field = "django.db.models.BigAutoField"
    name = "momcare_platform.modules.pregnancy.guidance"
    label = "guidance"
    verbose_name = "Patient instructions and pregnancy tips"
