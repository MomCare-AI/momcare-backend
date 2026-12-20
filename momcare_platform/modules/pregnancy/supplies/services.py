"""Supplies: items, the stock ledger, stock on hand and low stock (Phase 22,
design N3).

Every function runs inside an NGO session (``app.current_ngo_id``; the field
app's and the portal's) or, for the task sweep, under the bypass with an
explicit NGO filter. Stock on hand is always the ledger's sum, computed in the
database (``with_on_hand``): one aggregate per list, never a Python loop over
movements.

A distribution to a woman is the NGO's programme record of what it handed out
(iron-folic acid, calcium, a clean delivery kit...), not a prescription: it
names a woman of its own register only while she consents to the NGO keeping
her details, and it never touches a hospital table.
"""

from __future__ import annotations

from datetime import datetime

from django.db import IntegrityError, transaction
from django.db.models import F, IntegerField, OuterRef, Q, Subquery, Sum, Value
from django.db.models.functions import Coalesce
from django.utils import timezone

from momcare_platform.modules.pregnancy.supplies.models import CATEGORY_CHOICES, StockMovement, SupplyItem

MAX_QUANTITY = 1_000_000


class SupplyError(Exception):
    """A refused request; the message is safe to show."""

    def __init__(self, message: str, code: str = "invalid", status: int = 400, field: str | None = None, **extra):
        super().__init__(message)
        self.code = code
        self.status = status
        self.field = field
        self.extra = extra


# ── Stock on hand (derived) ─────────────────────────────────────────────────


def _on_hand_subquery():
    """The sum of an item's movements, as a subquery (so a list of items costs
    one query, and the sum is never a stored number)."""
    totals = (
        StockMovement.objects.filter(item=OuterRef("pk"))
        .order_by()
        .values("item")
        .annotate(total=Sum("change"))
        .values("total")
    )
    return Coalesce(Subquery(totals, output_field=IntegerField()), Value(0))


def with_on_hand(queryset):
    return queryset.annotate(on_hand=_on_hand_subquery())


def low_stock(queryset):
    """Active items whose stock on hand is at or below their reorder level."""
    return with_on_hand(queryset.filter(is_active=True)).filter(on_hand__lte=F("reorder_level"))


def on_hand(item: SupplyItem) -> int:
    return StockMovement.objects.filter(item=item).aggregate(total=Coalesce(Sum("change"), 0))["total"]


def is_low(item: SupplyItem, stock: int) -> bool:
    return item.is_active and stock <= item.reorder_level


# ── Items ───────────────────────────────────────────────────────────────────


def _clash(ngo_id, name: str, *, exclude=None) -> bool:
    queryset = SupplyItem.objects.filter(ngo_id=ngo_id, is_active=True, name__iexact=name)
    if exclude is not None:
        queryset = queryset.exclude(pk=exclude.pk)
    return queryset.exists()


def create_item(ngo, *, data: dict, by) -> SupplyItem:
    name = data["name"].strip()
    if _clash(ngo.pk, name):
        raise SupplyError("An active supply item already has this name.", "duplicate_name", 409, field="name")
    if data.get("category") not in dict(CATEGORY_CHOICES):
        raise SupplyError("Choose a category.", "invalid_category", field="category")
    return SupplyItem.objects.create(
        ngo=ngo,
        name=name,
        category=data["category"],
        unit=(data.get("unit") or "unit").strip(),
        reorder_level=data.get("reorder_level") or 0,
        description=(data.get("description") or "").strip(),
        created_by=by,
    )


@transaction.atomic
def update_item(item: SupplyItem, data: dict) -> SupplyItem:
    # Locked and re-read: saved over a concurrent retirement, the stale copy
    # wrote is_active back (a retired item active again, its task cancelled).
    item = SupplyItem.objects.select_for_update().get(pk=item.pk)
    if not item.is_active:
        raise SupplyError("This item is retired; it can no longer be edited.", "retired", 409)
    if "name" in data:
        name = data["name"].strip()
        if _clash(item.ngo_id, name, exclude=item):
            raise SupplyError("An active supply item already has this name.", "duplicate_name", 409, field="name")
        item.name = name
    for field in ("category", "unit", "reorder_level", "description"):
        if field in data:
            value = data[field]
            setattr(item, field, value.strip() if isinstance(value, str) else value)
    item.save(
        update_fields=[
            *(f for f in ("name", "category", "unit", "reorder_level", "description") if f in data),
            "updated_at",
        ]
    )
    return item


# ── Movements (the ledger) ──────────────────────────────────────────────────


def _signed(kind: str, quantity: int) -> int:
    if kind == StockMovement.KIND_ADJUST:
        if quantity == 0:
            raise SupplyError(
                "An adjustment changes the stock by a non-zero amount.", "zero_quantity", field="quantity"
            )
        return quantity
    if quantity <= 0:
        raise SupplyError("Give a quantity of at least 1.", "invalid_quantity", field="quantity")
    return quantity if kind == StockMovement.KIND_RECEIVE else -quantity


@transaction.atomic
def record_movement(
    item: SupplyItem,
    *,
    kind: str,
    quantity: int,
    by,
    via: str = StockMovement.VIA_PORTAL,
    occurred_at: datetime | None = None,
    batch_number: str = "",
    expiry_date=None,
    camp=None,
    member=None,
    home_visit=None,
    note: str = "",
    client_id=None,
    allow_negative: bool = False,
) -> tuple[StockMovement, bool]:
    """Add one movement to the ledger. ``(movement, created)``; a replayed
    client id returns the stored one.

    The item's row is locked first, so two movements at once cannot both read
    the same stock on hand. Going below zero is refused (409
    ``insufficient_stock``: record the receipt first) unless ``allow_negative``
    -- the field app's offline distributions, which already happened in the
    world and are kept rather than lost; the negative balance then shows on
    the item and in low stock for a coordinator to reconcile."""
    from momcare_platform.modules.pregnancy.community import services as community  # noqa: PLC0415

    if client_id is not None:
        stored = StockMovement.objects.filter(ngo_id=item.ngo_id, recorded_by=by, client_id=client_id).first()
        if stored is not None:
            return stored, False
    if kind not in dict(StockMovement.KIND_CHOICES):
        raise SupplyError("Choose a kind of movement.", "invalid_kind", field="kind")
    if abs(quantity) > MAX_QUANTITY:
        raise SupplyError(f"At most {MAX_QUANTITY} in one movement.", "invalid_quantity", field="quantity")
    change = _signed(kind, quantity)
    locked = SupplyItem.objects.select_for_update().get(pk=item.pk)
    # A field distribution that happened before the item was retired is
    # recorded all the same (design decision 10: it already happened; review
    # batch 54: a worker offline across the retirement lost it for good).
    happened_before_retirement = (
        via == StockMovement.VIA_FIELD_APP
        and occurred_at is not None
        and locked.deactivated_at is not None
        and occurred_at <= locked.deactivated_at
    )
    if not locked.is_active and not happened_before_retirement:
        raise SupplyError("This item is retired.", "retired", 409, field="item")
    if kind == StockMovement.KIND_TO_CAMP and camp is None:
        raise SupplyError("Name the camp the stock went to.", "camp_required", field="camp")
    if member is not None:
        if kind != StockMovement.KIND_DISTRIBUTE:
            raise SupplyError("Only a distribution names a woman.", "member_not_allowed", field="member")
        if not community.outreach_consent_held(member):
            raise SupplyError(
                "Her consent to the NGO keeping her details is not granted; record it without naming her.",
                "consent_withdrawn",
                409,
                field="member",
            )
    if home_visit is not None and member is not None and home_visit.member_id != member.pk:
        raise SupplyError("The home visit is not this woman's.", "visit_mismatch", field="home_visit")
    if change < 0 and not allow_negative:
        stock = on_hand(locked)
        if stock + change < 0:
            raise SupplyError(
                f"Only {stock} {locked.unit}(s) of {locked.name} on hand; record the receipt first.",
                "insufficient_stock",
                409,
                field="quantity",
                on_hand=stock,
            )
    try:
        with transaction.atomic():
            movement = StockMovement.objects.create(
                ngo_id=locked.ngo_id,
                item=locked,
                kind=kind,
                change=change,
                batch_number=(batch_number or "").strip()[:40],
                expiry_date=expiry_date,
                camp=camp,
                member=member,
                home_visit=home_visit if home_visit is not None else None,
                note=(note or "").strip()[:500],
                client_id=client_id,
                recorded_by=by,
                recorded_via=via,
                occurred_at=occurred_at or timezone.now(),
            )
    except IntegrityError:
        if client_id is None:
            raise
        stored = StockMovement.objects.filter(ngo_id=locked.ngo_id, recorded_by=by, client_id=client_id).first()
        if stored is None:
            raise
        return stored, False
    return movement, True


@transaction.atomic
@transaction.atomic
def retire_item(item: SupplyItem, *, by, reason: str) -> SupplyItem:
    """Out of the catalogue (kept, with its whole ledger). Its open low-stock
    task is cancelled."""
    from momcare_platform.modules.pregnancy.bands.models import NgoTask  # noqa: PLC0415

    item = SupplyItem.objects.select_for_update().get(pk=item.pk)  # two retires at once: one answer
    if not item.is_active:
        raise SupplyError("This item is already retired.", "already_retired", 409)
    cleaned = (reason or "").strip()
    if not cleaned:
        raise SupplyError("Say why the item is retired.", "reason_required", field="reason")
    item.deactivate(by=by, reason=cleaned[:500])
    NgoTask.objects.filter(supply_item=item, status__in=NgoTask.OPEN_STATUSES).update(
        status=NgoTask.STATUS_CANCELLED, resolution_note="Item retired", updated_at=timezone.now()
    )
    return item


# ── Payloads ────────────────────────────────────────────────────────────────


def item_payload(item: SupplyItem, *, stock: int | None = None) -> dict:
    stock = getattr(item, "on_hand", None) if stock is None else stock
    stock = on_hand(item) if stock is None else stock
    return {
        "id": str(item.pk),
        "name": item.name,
        "category": item.category,
        "category_label": item.get_category_display(),
        "unit": item.unit,
        "reorder_level": item.reorder_level,
        "on_hand": stock,
        "low_stock": is_low(item, stock),
        "description": item.description,
        "is_active": item.is_active,
        "deactivated_at": item.deactivated_at,
        "deactivation_reason": item.deactivation_reason or None,
        "created_at": item.created_at,
        "updated_at": item.updated_at,
    }


def movement_payload(movement: StockMovement) -> dict:
    """One ledger row. A woman is named by her register id and name (the NGO's
    own record) -- never anything from a hospital."""
    member = movement.member
    camp = movement.camp
    who = movement.recorded_by
    return {
        "id": str(movement.pk),
        "item_id": str(movement.item_id),
        "kind": movement.kind,
        "kind_label": movement.get_kind_display(),
        "quantity": movement.quantity,
        "change": movement.change,
        "batch_number": movement.batch_number or None,
        "expiry_date": movement.expiry_date,
        "camp": {"id": str(camp.pk), "title": camp.title} if camp is not None else None,
        "member": ({"id": str(member.pk), "name": member.name or "(de-identified)"} if member is not None else None),
        "home_visit_id": str(movement.home_visit_id) if movement.home_visit_id else None,
        # A hand-out note about a woman who withdrew goes with her name (review batch 32).
        "note": "" if member is not None and member.is_deidentified else movement.note,
        "recorded_by": {"id": str(who.pk), "name": who.full_name or who.email},
        "recorded_via": movement.recorded_via,
        "occurred_at": movement.occurred_at,
        "created_at": movement.created_at,
    }


def handed_out(queryset_filter: Q) -> list[dict]:
    """Quantities handed out (distributed to women and at camps) per item, for
    the impact report: supply quantities, not people, so never suppressed.
    Leftovers brought back from a camp (a positive adjust naming the camp,
    the documented workflow) are taken off: they were not handed out (review
    batch 54: the report counted them)."""
    rows = (
        StockMovement.objects.filter(
            queryset_filter,
            Q(kind__in=StockMovement.HANDED_OUT) | Q(kind=StockMovement.KIND_ADJUST, camp__isnull=False, change__gt=0),
        )
        .values("item__name", "item__category", "item__unit")
        .annotate(total=Sum("change"))
        .order_by("item__name")
    )
    return [
        {
            "item": row["item__name"],
            "category": row["item__category"],
            "unit": row["item__unit"],
            "quantity": max(0, -(row["total"] or 0)),
        }
        for row in rows
    ]
