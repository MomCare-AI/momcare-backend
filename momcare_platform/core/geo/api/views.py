"""``/api/meta/``: reference data every client needs before (and after) sign-in.

- ``validation-rules/``: every input rule as data (``core/common/validators.py``),
  so the web portal and the Flutter app read the same numbers the server
  enforces instead of keeping copies that drift.
- ``countries/`` and ``admin-areas/``: the address pickers (decision D23).

Open to anyone, like the hospital directory: registration needs them before an
account exists, and none of it is tenant data or PHI. Rate-limited per IP under
the ``meta`` scope instead of the anonymous daily budget, because a picker that
searches as the user types makes many small calls.
"""

from __future__ import annotations

from typing import ClassVar

from django.db.models import Q
from rest_framework import serializers
from rest_framework.authentication import BaseAuthentication
from rest_framework.permissions import AllowAny
from rest_framework.response import Response
from rest_framework.throttling import ScopedRateThrottle
from rest_framework.views import APIView

from momcare_platform.core.common.pagination import DefaultPagination
from momcare_platform.core.common.validators import rules_payload
from momcare_platform.core.geo.models import AdminArea, Country

GEONAMES_ATTRIBUTION = "Administrative areas: ISO 3166-2 (via pycountry) and GeoNames (geonames.org, CC BY 4.0)."


class ReferencePagination(DefaultPagination):
    """The usual envelope, sized for a picker: one page holds a whole country's
    provinces, or a province's districts, in the common case."""

    page_size = 500
    max_page_size = 1000


class MetaView(APIView):
    authentication_classes: ClassVar[list[type[BaseAuthentication]]] = []
    permission_classes = [AllowAny]
    throttle_classes = [ScopedRateThrottle]
    throttle_scope = "meta"


class ValidationRulesView(MetaView):
    def get(self, request):
        return Response(rules_payload())


class CountrySerializer(serializers.ModelSerializer):
    has_admin_areas = serializers.SerializerMethodField()

    class Meta:
        model = Country
        fields = ["code", "name", "alpha_3", "has_admin_areas"]

    def get_has_admin_areas(self, obj) -> bool:
        return obj.code in self.context.get("with_areas", set())


class AdminAreaSerializer(serializers.ModelSerializer):
    country_code = serializers.CharField(source="country_id", read_only=True)
    parent_id = serializers.IntegerField(read_only=True)

    class Meta:
        model = AdminArea
        fields = ["id", "name", "level", "country_code", "parent_id", "code", "subdivision_type", "source"]


class CountryListView(MetaView):
    """``?search=`` matches the name or the code."""

    def get(self, request):
        queryset = Country.objects.all()
        search = request.query_params.get("search", "").strip()
        if search:
            queryset = queryset.filter(Q(name__icontains=search) | Q(code__iexact=search))
        with_areas = set(AdminArea.objects.values_list("country_id", flat=True).distinct())
        paginator = ReferencePagination()
        page = paginator.paginate_queryset(queryset.order_by("name"), request, view=self)
        return paginator.get_paginated_response(
            CountrySerializer(page, many=True, context={"with_areas": with_areas}).data
        )


class AdminAreaListView(MetaView):
    """``?country=PK`` (required), ``?level=1|2`` (default 1), ``?parent=<id>``
    (districts of one province), ``?search=`` (name contains)."""

    def get(self, request):
        params = request.query_params
        country = params.get("country", "").strip().upper()
        if not country:
            return Response({"country": ["This query parameter is required (ISO code, e.g. PK)."]}, status=400)
        try:
            level = int(params.get("level", AdminArea.LEVEL_1))
        except ValueError:
            level = 0
        if level not in (AdminArea.LEVEL_1, AdminArea.LEVEL_2):
            return Response({"level": ["Must be 1 (province / state) or 2 (district)."]}, status=400)

        queryset = AdminArea.objects.filter(country_id=country, level=level)
        parent = params.get("parent", "").strip()
        if parent:
            if not (parent.isascii() and parent.isdigit()):  # "²".isdigit() is True; int() of it was a 500
                return Response({"parent": ["Must be the id of a first-level area."]}, status=400)
            queryset = queryset.filter(parent_id=int(parent))
        search = params.get("search", "").strip()
        if search:
            queryset = queryset.filter(name__icontains=search)

        paginator = ReferencePagination()
        page = paginator.paginate_queryset(queryset.order_by("name", "id"), request, view=self)
        response = paginator.get_paginated_response(AdminAreaSerializer(page, many=True).data)
        response.data["attribution"] = GEONAMES_ATTRIBUTION
        return response
