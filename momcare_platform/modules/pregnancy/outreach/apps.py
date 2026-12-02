from django.apps import AppConfig


class OutreachConfig(AppConfig):
    """An NGO's outreach work (Phase 10B): health camps (MC-052), funded
    programmes and their beneficiaries, and the de-identified reports. A module
    because beneficiaries hold bands and reports count bands and emergencies."""

    default_auto_field = "django.db.models.BigAutoField"
    name = "momcare_platform.modules.pregnancy.outreach"
    label = "outreach"
