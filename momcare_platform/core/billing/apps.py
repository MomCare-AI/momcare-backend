from django.apps import AppConfig


class BillingConfig(AppConfig):
    default_auto_field = "django.db.models.BigAutoField"
    name = "momcare_platform.core.billing"
    label = "billing"
    verbose_name = "Plans, subscriptions and invoices"
