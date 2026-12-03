from django.apps import AppConfig


class MentalHealthConfig(AppConfig):
    default_auto_field = "django.db.models.BigAutoField"
    name = "momcare_platform.modules.pregnancy.mental_health"
    label = "mental_health"
    verbose_name = "Mental-health screening"
