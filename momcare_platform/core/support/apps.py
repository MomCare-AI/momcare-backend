from django.apps import AppConfig


class SupportConfig(AppConfig):
    default_auto_field = "django.db.models.BigAutoField"
    name = "momcare_platform.core.support"
    label = "support"
    verbose_name = "Announcements and the support desk"
