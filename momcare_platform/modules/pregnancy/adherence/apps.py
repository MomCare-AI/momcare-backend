from django.apps import AppConfig


class AdherenceConfig(AppConfig):
    default_auto_field = "django.db.models.BigAutoField"
    name = "momcare_platform.modules.pregnancy.adherence"
    label = "adherence"
    verbose_name = "Medicine adherence and exercise logs"
