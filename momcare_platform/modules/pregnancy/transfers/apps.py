from django.apps import AppConfig


class TransfersConfig(AppConfig):
    default_auto_field = "django.db.models.BigAutoField"
    name = "momcare_platform.modules.pregnancy.transfers"
    label = "transfers"
    verbose_name = "Patient transfers between hospitals"
