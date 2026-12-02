from django.apps import AppConfig


class BandsConfig(AppConfig):
    """The NGO band programme (Phase 10A): NGO-owned band inventory, loans to a
    mother or a hospital, band applications and field follow-up tasks. A module
    because it builds on ``Device`` (modules/pregnancy/vitals); the NGO tenant
    itself is core (``core.ngo``)."""

    default_auto_field = "django.db.models.BigAutoField"
    name = "momcare_platform.modules.pregnancy.bands"
    label = "bands"
