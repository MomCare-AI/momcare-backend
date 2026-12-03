from django.apps import AppConfig


class DeliveryConfig(AppConfig):
    default_auto_field = "django.db.models.BigAutoField"
    name = "momcare_platform.modules.pregnancy.delivery"
    label = "delivery"
    verbose_name = "Birth and postnatal care"
