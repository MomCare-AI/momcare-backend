from django.apps import AppConfig


class MessagingConfig(AppConfig):
    default_auto_field = "django.db.models.BigAutoField"
    name = "momcare_platform.modules.pregnancy.messaging"
    label = "messaging"
    verbose_name = "Messages between a patient and her care team"
