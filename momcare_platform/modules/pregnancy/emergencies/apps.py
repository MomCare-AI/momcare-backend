from django.apps import AppConfig


class EmergenciesConfig(AppConfig):
    """Emergency transport (Phase 10B): NGO ambulances and crews, emergency cases
    raised by her SOS or a clinician's request, first-to-accept routing between
    the NGOs covering her district (D15), the time-limited access grant, and the
    case-linked coordination notes between an NGO and a hospital. A module
    because it raises SOS alerts (``modules/pregnancy/alerts``) and links band
    loans (``modules/pregnancy/bands``); the NGO tenant itself is core."""

    default_auto_field = "django.db.models.BigAutoField"
    name = "momcare_platform.modules.pregnancy.emergencies"
    label = "emergencies"
