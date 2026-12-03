from django.apps import AppConfig


class CompanionConfig(AppConfig):
    default_auto_field = "django.db.models.BigAutoField"
    name = "momcare_platform.modules.pregnancy.companion"
    label = "companion"
    verbose_name = "Patient-app companions"
