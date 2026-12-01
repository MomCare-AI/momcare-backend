from django.apps import AppConfig


class GeoConfig(AppConfig):
    default_auto_field = "django.db.models.BigAutoField"
    name = "momcare_platform.core.geo"
    label = "geo"
    verbose_name = "Countries and administrative areas"
