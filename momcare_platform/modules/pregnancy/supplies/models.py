"""Supplies inventory beyond bands (Phase 22, design N3).

Two tables, both under the NGO tenant (RLS on ``app.current_ngo_id``,
fail-closed): ``SupplyItem`` (what the NGO stocks) and ``StockMovement`` (an
append-only ledger). **Stock on hand is derived** -- the sum of an item's
movements, computed in the database on read -- so there is no stored count to
drift from its history (the project's one-source-of-truth rule). Low stock is
derived the same way (on hand at or below the item's reorder level); the
``generate_ngo_tasks`` sweep opens one ``low_stock`` task per item for a
coordinator to act on.

**Not a prescription.** Distributing iron-folic acid or calcium is a programme
record of what the NGO handed out, never a medicine on her hospital record: no
hospital table is written, and nothing here reaches a care plan.

A movement is never edited or deleted (database trigger); a mistake is put
right by an ``adjust`` movement that says why.
"""

from __future__ import annotations

from django.conf import settings
from django.db import models
from django.db.models import Q
from django.db.models.functions import Lower
from django.utils import timezone

from momcare_platform.core.common.models import Deactivatable, TimeStampedModel, UUIDPrimaryKeyModel

CATEGORY_IFA = "ifa_tablets"
CATEGORY_CALCIUM = "calcium"
CATEGORY_ORS = "ors"
CATEGORY_DELIVERY_KIT = "clean_delivery_kit"
CATEGORY_TEST_STRIPS = "test_strips"
CATEGORY_OTHER = "other"
CATEGORY_CHOICES = [
    (CATEGORY_IFA, "Iron-folic acid tablets"),
    (CATEGORY_CALCIUM, "Calcium tablets"),
    (CATEGORY_ORS, "Oral rehydration salts"),
    (CATEGORY_DELIVERY_KIT, "Clean delivery kit"),
    (CATEGORY_TEST_STRIPS, "Test strips"),
    (CATEGORY_OTHER, "Other"),
]


class SupplyItem(UUIDPrimaryKeyModel, Deactivatable, TimeStampedModel):
    """One thing the NGO stocks, counted in ``unit`` (tablet, strip, kit...).
    ``reorder_level``: at or below this many on hand the item is low."""

    ngo = models.ForeignKey("ngo.Ngo", on_delete=models.PROTECT, related_name="supply_items")
    name = models.CharField(max_length=100)
    category = models.CharField(max_length=20, choices=CATEGORY_CHOICES, default=CATEGORY_OTHER)
    unit = models.CharField(max_length=20, default="unit")
    reorder_level = models.PositiveIntegerField(default=0)
    description = models.CharField(max_length=500, blank=True)
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name="+"
    )

    class Meta:
        ordering = ["name"]
        constraints = [
            models.UniqueConstraint(
                Lower("name"), "ngo", condition=Q(is_active=True), name="supply_item_name_unique_per_ngo"
            ),
        ]

    def __str__(self) -> str:
        return self.name


class StockMovement(UUIDPrimaryKeyModel):
    """One change to an item's stock, append-only (a database trigger refuses
    UPDATE and DELETE, even through the bypass).

    ``change`` is signed: what the stock on hand moved by. Its sign follows the
    kind (CHECK): ``receive`` adds; ``distribute`` (to a woman), ``to_camp``
    (taken to a camp and handed out there) and ``expire`` take away;
    ``adjust`` (a count, a correction, leftovers brought back from a camp)
    may do either but never zero."""

    KIND_RECEIVE = "receive"
    KIND_DISTRIBUTE = "distribute"
    KIND_TO_CAMP = "to_camp"
    KIND_EXPIRE = "expire"
    KIND_ADJUST = "adjust"
    KIND_CHOICES = [
        (KIND_RECEIVE, "Received"),
        (KIND_DISTRIBUTE, "Distributed to a woman"),
        (KIND_TO_CAMP, "Taken to a camp and handed out there"),
        (KIND_EXPIRE, "Expired, removed from stock"),
        (KIND_ADJUST, "Adjusted (a count or a correction)"),
    ]
    OUTGOING = (KIND_DISTRIBUTE, KIND_TO_CAMP, KIND_EXPIRE)
    # What the impact report counts as handed out.
    HANDED_OUT = (KIND_DISTRIBUTE, KIND_TO_CAMP)

    VIA_PORTAL = "ngo_portal"
    VIA_FIELD_APP = "field_app"
    VIA_CHOICES = [(VIA_PORTAL, "NGO portal"), (VIA_FIELD_APP, "Field app")]

    ngo = models.ForeignKey("ngo.Ngo", on_delete=models.PROTECT, related_name="+")
    item = models.ForeignKey(SupplyItem, on_delete=models.PROTECT, related_name="movements")
    kind = models.CharField(max_length=12, choices=KIND_CHOICES)
    change = models.IntegerField()
    batch_number = models.CharField(max_length=40, blank=True)
    expiry_date = models.DateField(null=True, blank=True)
    # What it was for (each optional): a camp, a woman in the register, the
    # home visit it was handed out at.
    camp = models.ForeignKey(
        "outreach.HealthCamp", null=True, blank=True, on_delete=models.PROTECT, related_name="stock_movements"
    )
    member = models.ForeignKey(
        "community.CommunityMember", null=True, blank=True, on_delete=models.PROTECT, related_name="supplies"
    )
    home_visit = models.ForeignKey(
        "community.HomeVisit", null=True, blank=True, on_delete=models.PROTECT, related_name="supplies"
    )
    note = models.CharField(max_length=500, blank=True)
    # The field app's id for an offline distribution (design X7).
    client_id = models.UUIDField(null=True, blank=True)
    recorded_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+")
    recorded_via = models.CharField(max_length=12, choices=VIA_CHOICES, default=VIA_PORTAL)
    # When it happened (the field app may sync days later); ``created_at`` is
    # when the server stored it.
    occurred_at = models.DateTimeField(default=timezone.now)
    created_at = models.DateTimeField(default=timezone.now)

    class Meta:
        ordering = ["-occurred_at", "-created_at"]
        indexes = [
            models.Index(fields=["item", "occurred_at"]),
            models.Index(fields=["ngo", "kind", "occurred_at"]),
        ]
        constraints = [
            models.UniqueConstraint(
                fields=["ngo", "recorded_by", "client_id"],
                condition=Q(client_id__isnull=False),
                name="stock_movement_client_id_unique",
            ),
            # The sign follows the kind.
            models.CheckConstraint(
                condition=(
                    Q(kind="receive", change__gt=0)
                    | Q(kind__in=["distribute", "to_camp", "expire"], change__lt=0)
                    | (Q(kind="adjust") & ~Q(change=0))
                ),
                name="stock_movement_sign_follows_kind",
            ),
            # A camp movement names its camp.
            models.CheckConstraint(
                condition=~Q(kind="to_camp") | Q(camp__isnull=False),
                name="stock_movement_to_camp_names_camp",
            ),
        ]

    @property
    def quantity(self) -> int:
        return abs(self.change)
