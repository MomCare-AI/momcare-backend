from django.apps import AppConfig


class NotificationsConfig(AppConfig):
    default_auto_field = "django.db.models.BigAutoField"
    name = "momcare_platform.core.notifications"
    label = "notifications"
    verbose_name = "Notifications and email outbox"

    def ready(self):
        import momcare_platform.core.notifications.admin  # noqa: F401,PLC0415
