from django.apps import AppConfig


class SuppliesConfig(AppConfig):
    """An NGO's supplies beyond bands (Phase 22, design N3): the items it
    stocks (iron-folic acid, calcium, ORS, clean delivery kits, test strips...)
    and an append-only ledger of stock movements -- received, distributed to a
    woman or at a camp, expired, adjusted. Stock on hand is the ledger's sum,
    never a stored number. NGO tenant (``app.current_ngo_id``). A module: a
    distribution names a woman in the community register or a camp."""

    default_auto_field = "django.db.models.BigAutoField"
    name = "momcare_platform.modules.pregnancy.supplies"
    label = "supplies"
    verbose_name = "Supplies (NGO inventory)"
