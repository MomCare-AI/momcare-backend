from django.apps import AppConfig


class FamilyConfig(AppConfig):
    default_auto_field = "django.db.models.BigAutoField"
    name = "momcare_platform.modules.pregnancy.family"
    label = "family"
    verbose_name = "Family access"

    def ready(self) -> None:
        # Withdrawing her family_access consent revokes every grant (design X5).
        from momcare_platform.core.patients.consents import consent_changed  # noqa: PLC0415
        from momcare_platform.modules.pregnancy.family import services  # noqa: PLC0415

        consent_changed.connect(services.on_consent_changed, dispatch_uid="family.on_consent_changed")
