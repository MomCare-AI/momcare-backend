from django.apps import AppConfig


class CommunityConfig(AppConfig):
    """NGO field work (Phase 21, design N1/N2): the NGO's own register of the
    women it serves, their NGO-side consent, home visits with danger-sign and
    screening checks (synced from the field app), and community referrals with
    a closed loop to a hospital. A module, not core: it reads the danger-sign
    catalogue and the safety net, and onboarding reaches it through importlib."""

    default_auto_field = "django.db.models.BigAutoField"
    name = "momcare_platform.modules.pregnancy.community"
    label = "community"
    verbose_name = "Community (NGO field work)"
