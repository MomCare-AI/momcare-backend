from django.apps import AppConfig


class NutritionConfig(AppConfig):
    default_auto_field = "django.db.models.BigAutoField"
    name = "momcare_platform.modules.pregnancy.nutrition"
    label = "nutrition"
    verbose_name = "Nutrition daily log"
