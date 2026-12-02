from django.apps import AppConfig


class PrivacyConfig(AppConfig):
    default_auto_field = "django.db.models.BigAutoField"
    name = "momcare_platform.modules.pregnancy.privacy"
    label = "privacy"
    verbose_name = "Data rights: her data export and account closure"
