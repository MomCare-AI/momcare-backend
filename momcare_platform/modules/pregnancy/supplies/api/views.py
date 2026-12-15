"""Supplies API (Phase 22, design N3): ``/api/ngo/supplies/...``.

NGO portal (``IsNgoMember``: the NGO's admin and coordinators). Every view
composes ``NgoScopedQuerysetMixin`` and scopes before any lookup, so another
NGO's item, camp or woman is a 404 (or a field error), never a 403; the request
sets only ``app.current_ngo_id`` (RLS, the second layer). Field workers record
distributions through the field app's sync (``distribution`` items), never
here.
"""

from __future__ import annotations

from django.core.exceptions import ValidationError as DjangoValidationError
from django.db.models import F
from django.utils.dateparse import parse_date
from rest_framework import status
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView

from momcare_platform.core.common.pagination import DefaultPagination
from momcare_platform.core.common.permissions import IsNgoMember
from momcare_platform.core.common.scoping import NgoScopedQuerysetMixin
from momcare_platform.modules.pregnancy.supplies import services
from momcare_platform.modules.pregnancy.supplies.api.serializers import (
    MovementSerializer,
    ReasonSerializer,
    SupplyItemSerializer,
)
from momcare_platform.modules.pregnancy.supplies.models import CATEGORY_CHOICES, StockMovement, SupplyItem

ITEM_NOT_FOUND = {"detail": "Supply item not found."}


def error_response(exc: services.SupplyError) -> Response:
    body: dict = {"detail": str(exc), "code": exc.code, **exc.extra}
    if exc.field:
        body[exc.field] = [str(exc)]
    return Response(body, status=exc.status)


def _get(queryset, pk):
    try:
        return queryset.get(pk=pk)
    except queryset.model.DoesNotExist, DjangoValidationError, ValueError, TypeError:
        return None


class SupplyView(NgoScopedQuerysetMixin, APIView):
    permission_classes = [IsAuthenticated, IsNgoMember]

    def items(self):
        return services.with_on_hand(self.scope_to_ngo(SupplyItem.objects.all()))

    def get_item(self, item_id):
        return _get(self.items(), item_id)

    def paginate(self, rows, build):
        paginator = DefaultPagination()
        page = paginator.paginate_queryset(rows, self.request, view=self)
        return paginator.get_paginated_response([build(row) for row in page])


class SupplyListView(SupplyView):
    """``GET /api/ngo/supplies/`` -- the NGO's items with stock on hand (the
    ledger's sum) and whether each is low; ``?category=``,
    ``?is_active=true|false|all`` (default true), ``?low_stock=true``.
    ``POST {name, category, unit?, reorder_level?, description?}`` adds an
    item (stock starts at 0: record a receipt)."""

    def get(self, request):
        queryset = self.items().order_by("name", "id")
        params = request.query_params
        active = params.get("is_active", "true")
        if active in ("true", "false"):
            queryset = queryset.filter(is_active=active == "true")
        if params.get("category") in dict(CATEGORY_CHOICES):
            queryset = queryset.filter(category=params["category"])
        if params.get("low_stock") == "true":
            # On the list already narrowed (review batch 38: a fresh queryset here
            # dropped ?category=, so every category's low items came back).
            queryset = queryset.filter(is_active=True, on_hand__lte=F("reorder_level"))
        return self.paginate(queryset, services.item_payload)

    def post(self, request):
        body = SupplyItemSerializer(data=request.data)
        body.is_valid(raise_exception=True)
        try:
            item = services.create_item(request.user.ngo, data=body.validated_data, by=request.user)
        except services.SupplyError as exc:
            return error_response(exc)
        return Response(services.item_payload(item, stock=0), status=status.HTTP_201_CREATED)


class LowStockView(SupplyView):
    """``GET /api/ngo/supplies/low-stock/`` -- active items at or below their
    reorder level, lowest first (derived on read; the sweep opens a
    ``low_stock`` task per item)."""

    def get(self, request):
        queryset = services.low_stock(self.scope_to_ngo(SupplyItem.objects.all())).order_by("on_hand", "name", "id")
        return self.paginate(queryset, services.item_payload)


class SupplyDetailView(SupplyView):
    """``GET``; ``PATCH {name?, category?, unit?, reorder_level?,
    description?}`` while active."""

    def get(self, request, item_id):
        item = self.get_item(item_id)
        if item is None:
            return Response(ITEM_NOT_FOUND, status=status.HTTP_404_NOT_FOUND)
        return Response(services.item_payload(item))

    def patch(self, request, item_id):
        item = self.get_item(item_id)
        if item is None:
            return Response(ITEM_NOT_FOUND, status=status.HTTP_404_NOT_FOUND)
        body = SupplyItemSerializer(data=request.data, partial=True)
        body.is_valid(raise_exception=True)
        try:
            services.update_item(item, body.validated_data)
        except services.SupplyError as exc:
            return error_response(exc)
        return Response(services.item_payload(self.get_item(item.pk)))


class SupplyRetireView(SupplyView):
    """``POST /api/ngo/supplies/{id}/retire/ {reason}`` -- out of the
    catalogue (kept, with its ledger)."""

    def post(self, request, item_id):
        item = self.get_item(item_id)
        if item is None:
            return Response(ITEM_NOT_FOUND, status=status.HTTP_404_NOT_FOUND)
        body = ReasonSerializer(data=request.data)
        body.is_valid(raise_exception=True)
        try:
            services.retire_item(item, by=request.user, reason=body.validated_data["reason"])
        except services.SupplyError as exc:
            return error_response(exc)
        return Response(services.item_payload(self.get_item(item.pk)))


class SupplyMovementListView(SupplyView):
    """``GET /api/ngo/supplies/{id}/movements/`` -- the item's ledger, newest
    first (``?kind=``, ``?from=YYYY-MM-DD&to=``). ``POST {kind, quantity,
    occurred_at?, batch_number?, expiry_date?, camp?, member?, note?}`` adds a
    movement: receive / distribute (to a woman of the register, with her
    consent) / to_camp (a camp of this NGO) / expire / adjust (signed, with a
    note). Going below zero is 409 ``insufficient_stock``."""

    def get(self, request, item_id):
        item = self.get_item(item_id)
        if item is None:
            return Response(ITEM_NOT_FOUND, status=status.HTTP_404_NOT_FOUND)
        queryset = (
            StockMovement.objects.filter(item=item)
            .select_related("item", "camp", "member", "recorded_by")
            .order_by("-occurred_at", "-created_at", "-id")
        )
        params = request.query_params
        if params.get("kind") in dict(StockMovement.KIND_CHOICES):
            queryset = queryset.filter(kind=params["kind"])
        try:
            start, end = parse_date(params.get("from") or ""), parse_date(params.get("to") or "")
        except ValueError:
            return Response({"from": ["Use dates like 2026-12-04."]}, status=status.HTTP_400_BAD_REQUEST)
        # A junk date (parse_date -> None) dropped the filter and returned the
        # whole ledger as if it were the period asked for.
        for name, value in (("from", start), ("to", end)):
            if params.get(name) and (value is None or not 1900 <= value.year <= 2100):
                return Response({name: ["Use dates like 2026-12-04."]}, status=status.HTTP_400_BAD_REQUEST)
        if start and end and start > end:
            return Response({"to": ["Must be on or after from."]}, status=status.HTTP_400_BAD_REQUEST)
        if start:
            queryset = queryset.filter(occurred_at__date__gte=start)
        if end:
            queryset = queryset.filter(occurred_at__date__lte=end)
        return self.paginate(queryset, services.movement_payload)

    def post(self, request, item_id):
        from momcare_platform.modules.pregnancy.community.models import CommunityMember  # noqa: PLC0415
        from momcare_platform.modules.pregnancy.outreach.models import HealthCamp  # noqa: PLC0415

        item = self.get_item(item_id)
        if item is None:
            return Response(ITEM_NOT_FOUND, status=status.HTTP_404_NOT_FOUND)
        body = MovementSerializer(data=request.data)
        body.is_valid(raise_exception=True)
        data = body.validated_data
        camp = member = None
        if data.get("camp"):
            camp = _get(self.scope_to_ngo(HealthCamp.objects.all()), data["camp"])
            if camp is None:
                return Response({"camp": ["Choose one of your NGO's camps."]}, status=status.HTTP_400_BAD_REQUEST)
        if data.get("member"):
            member = _get(self.scope_to_ngo(CommunityMember.objects.all()), data["member"])
            if member is None:
                return Response({"member": ["Not one of your community members."]}, status=400)
        try:
            movement, _created = services.record_movement(
                item,
                kind=data["kind"],
                quantity=data["quantity"],
                by=request.user,
                occurred_at=data.get("occurred_at"),
                batch_number=data["batch_number"],
                expiry_date=data.get("expiry_date"),
                camp=camp,
                member=member,
                note=data["note"],
            )
        except services.SupplyError as exc:
            return error_response(exc)
        movement = StockMovement.objects.select_related("item", "camp", "member", "recorded_by").get(pk=movement.pk)
        return Response(
            {"movement": services.movement_payload(movement), "item": services.item_payload(self.get_item(item.pk))},
            status=status.HTTP_201_CREATED,
        )
