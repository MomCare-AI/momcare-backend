from django.apps import AppConfig


class RemindersConfig(AppConfig):
    default_auto_field = "django.db.models.BigAutoField"
    name = "momcare_platform.modules.pregnancy.reminders"
    label = "reminders"
    verbose_name = "Clinical reminders"
