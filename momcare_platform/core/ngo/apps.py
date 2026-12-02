from django.apps import AppConfig


class NgoConfig(AppConfig):
    default_auto_field = "django.db.models.BigAutoField"
    name = "momcare_platform.core.ngo"
    label = "ngo"

    def ready(self) -> None:
        from momcare_platform.core.ngo import signals  # noqa: F401, PLC0415
