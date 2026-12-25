"""Nutrition daily log endpoints (Phase 14, MC-020).

Mobile (hers; enrolled pregnancy required for anything that logs or scores, D18):

- ``GET /api/my-nutrition/foods/?q=`` -- food search: South Asian dishes from
  the INDB dish table first (``dish_source``), then FatSecret with a key, then
  USDA FoodData Central with a key, then the local USDA SR28 table
  (``provider`` says which of those answered); Urdu words are translated for
  the external ones (``translated_query``).
- ``GET /api/my-nutrition/foods/{provider}/{food_id}/`` -- one food's servings.
- ``GET|POST /api/my-nutrition/entries/`` (``?date=``, default her today) and
  ``GET|PATCH|DELETE /api/my-nutrition/entries/{id}/`` -- today/yesterday only
  for writes.
- ``GET /api/my-nutrition/score/?date=`` and ``GET /api/my-nutrition/scores/?from=&to=``.
- ``GET|POST /api/my-nutrition/water/`` (``?date=``, default her today; POST
  ``{amount_ml, drink?, date?, client_id?}`` -> 201, a replayed client_id ->
  200 ``sync_status: duplicate``), ``GET|PATCH|DELETE
  /api/my-nutrition/water/{id}/`` (today/yesterday only for writes) and
  ``GET /api/my-nutrition/water/days/?from=&to=`` (daily totals). The list and
  days answers carry the cited ``reference`` (never a score).
- ``POST /api/my-nutrition/photos/`` (multipart; the analysis runs inline, or
  on the ``ai`` queue with a broker -- poll ``GET .../photos/{id}/`` while
  ``analysis.status`` is ``pending``), ``POST .../photos/{id}/analyse/``
  (retry after consent or a failure), ``POST .../photos/{id}/estimate/`` (her
  edited list -> fresh totals, nothing saved), ``POST .../photos/{id}/confirm/``,
  ``POST .../photos/{id}/discard/``, ``GET .../photos/{id}/file-link/``.

Web (hospital staff, scoped to the caller's hospital before every lookup):
``GET /api/pregnancies/{id}/nutrition-log/?from=&to=`` and
``GET /api/pregnancies/{id}/nutrition-score/?date=``. Staff never write her log.
The log's days carry ``water`` (her drinks' total and count, 11 Dec 2026).

Meta: ``GET /api/meta/nutrition-requirements/`` -- the sourced table.
"""

from __future__ import annotations

from datetime import date, timedelta

from rest_framework import status
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView

from momcare_platform.core.common.gating import FeatureGatedView
from momcare_platform.core.common.parsers import SafeFormParser, SafeMultiPartParser
from momcare_platform.core.media import links
from momcare_platform.core.media.api.views import UPLOAD_THROTTLES, rejected
from momcare_platform.core.media.validation import UploadRejected
from momcare_platform.core.patients.models import Pregnancy
from momcare_platform.modules.pregnancy.nutrition import foods, photo_analysis, services, water
from momcare_platform.modules.pregnancy.nutrition.api.serializers import (
    EntryCreateSerializer,
    EntryUpdateSerializer,
    PhotoConfirmSerializer,
    PhotoEstimateSerializer,
    PhotoUploadSerializer,
    WaterCreateSerializer,
    WaterUpdateSerializer,
    entry_body,
    photo_body,
    water_body,
)
from momcare_platform.modules.pregnancy.nutrition.models import HydrationEntry, MealEntry, MealPhoto
from momcare_platform.modules.pregnancy.nutrition.requirements import reference_payload
from momcare_platform.modules.pregnancy.shared import (
    ENROLMENT_REQUIRED,
    PREGNANCY_NOT_FOUND,
    HerView,
    StaffScopedView,
    as_uuid,
    local_today,
    parse_day,
)

ENTRY_NOT_FOUND = {"detail": "Food entry not found."}
DRINK_NOT_FOUND = {"detail": "Drink not found."}
PHOTO_NOT_FOUND = {"detail": "Meal photo not found."}
FOOD_NOT_FOUND = {"detail": "Food not found."}
MIN_QUERY = 2
DEFAULT_LOG_DAYS = 7


def _error(exc: services.NutritionError) -> Response:
    body: dict = {exc.field: [exc.detail]} if exc.field else {"detail": exc.detail}
    if exc.code:
        body["code"] = exc.code
    return Response({**body, **(exc.extra or {})}, status=exc.status)


def _range(request, today: date, *, default_days: int):
    start, error = parse_day(request.query_params.get("from"), field="from")
    if error:
        return None, None, error
    end, error = parse_day(request.query_params.get("to"), field="to")
    if error:
        return None, None, error
    end = end or today
    start = start or end - timedelta(days=default_days - 1)
    if start > end:
        return None, None, Response({"from": ["Must be on or before 'to'."]}, status=status.HTTP_400_BAD_REQUEST)
    if (end - start).days + 1 > services.MAX_RANGE_DAYS:
        return (
            None,
            None,
            Response(
                {"from": [f"At most {services.MAX_RANGE_DAYS} days at once."]}, status=status.HTTP_400_BAD_REQUEST
            ),
        )
    return start, end, None


def _score_body(pregnancy: Pregnancy, score: dict, context: dict, *, for_staff: bool) -> dict:
    body = {
        **score,
        "gestational_age": context["gestational_age"],
        "trimester": context["trimester"],
        "conditions": sorted(context["conditions"]),
        "reviewed_by_clinician": False,
    }
    if for_staff:
        body["condition_evidence"] = context["conditions"]
        body["pregnancy_id"] = str(pregnancy.pk)
    return body


class NutritionRequirementsView(APIView):
    permission_classes = [IsAuthenticated]

    def get(self, request):
        return Response(reference_payload())


# ── Hers ──────────────────────────────────────────────────────────────────────


class MyFoodSearchView(FeatureGatedView, HerView):
    feature_key = "nutrition"

    def get(self, request):
        query = (request.query_params.get("q") or "").strip()
        if len(query) < MIN_QUERY:
            return Response({"q": [f"Type at least {MIN_QUERY} letters."]}, status=status.HTTP_400_BAD_REQUEST)
        return Response(foods.search(query[:100]))


class MyFoodDetailView(FeatureGatedView, HerView):
    feature_key = "nutrition"

    def get(self, request, provider, food_id):
        source = foods.provider_named(provider)
        if source is None:
            return Response(FOOD_NOT_FOUND, status=status.HTTP_404_NOT_FOUND)
        try:
            food = source.get(food_id)
        except foods.ProviderUnavailable:
            return Response(
                {"detail": "Food search is not answering right now.", "code": "food_provider_unavailable"},
                status=status.HTTP_503_SERVICE_UNAVAILABLE,
            )
        if food is None:
            return Response(FOOD_NOT_FOUND, status=status.HTTP_404_NOT_FOUND)
        return Response(food.as_dict())


class MyNutritionView(FeatureGatedView, HerView):
    # Phase 16: the hospital's switch (the photo views below use meal_photo_ai).
    feature_key = "nutrition"

    def my_entries(self):
        return self.her_rows(MealEntry.objects.filter(is_deleted=False))

    def my_entry(self, entry_id):
        pk = as_uuid(entry_id)
        if pk is None:
            return None
        return self.my_entries().filter(pk=pk).select_related("pregnancy__patient__location").first()

    def my_photo(self, photo_id):
        pk = as_uuid(photo_id)
        if pk is None:
            return None
        return (
            self.her_rows(MealPhoto.objects.all())
            .filter(pk=pk)
            .select_related("asset", "patient", "pregnancy__patient__location")
            .first()
        )


class MyEntryListCreateView(MyNutritionView):
    def get(self, request):
        pregnancy = self.her_pregnancy()
        if pregnancy is None:
            return Response(ENROLMENT_REQUIRED, status=status.HTTP_403_FORBIDDEN)
        day, error = parse_day(request.query_params.get("date"), field="date")
        if error:
            return error
        day = day or local_today(pregnancy)
        entries = self.my_entries().filter(pregnancy=pregnancy, log_date=day).order_by("created_at", "id")
        editable = services.editable(pregnancy, day)
        return Response(
            {"date": day, "editable": editable, "entries": [entry_body(e, editable=editable) for e in entries]}
        )

    def post(self, request):
        pregnancy = self.her_pregnancy()
        if pregnancy is None:
            return Response(ENROLMENT_REQUIRED, status=status.HTTP_403_FORBIDDEN)
        serializer = EntryCreateSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        data = serializer.validated_data
        try:
            entry, created = services.log_food(
                pregnancy,
                by=request.user,
                day=data.get("date") or local_today(pregnancy),
                meal_slot=data["meal_slot"],
                item=data,
                source=MealEntry.SOURCE_TYPED if data.get("typed_name") else MealEntry.SOURCE_SEARCH,
                client_id=data.get("client_id"),
            )
        except services.NutritionError as exc:
            return _error(exc)
        body = {
            **entry_body(entry, editable=not entry.is_deleted and services.editable(pregnancy, entry.log_date)),
            "sync_status": "created" if created else "duplicate",
        }
        return Response(body, status=status.HTTP_201_CREATED if created else status.HTTP_200_OK)


class MyEntryDetailView(MyNutritionView):
    def get(self, request, entry_id):
        entry = self.my_entry(entry_id)
        if entry is None:
            return Response(ENTRY_NOT_FOUND, status=status.HTTP_404_NOT_FOUND)
        return Response(entry_body(entry, editable=services.editable(entry.pregnancy, entry.log_date)))

    def patch(self, request, entry_id):
        entry = self.my_entry(entry_id)
        if entry is None:
            return Response(ENTRY_NOT_FOUND, status=status.HTTP_404_NOT_FOUND)
        serializer = EntryUpdateSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        try:
            entry = services.update_entry(entry, serializer.validated_data)
        except services.NutritionError as exc:
            return _error(exc)
        return Response(entry_body(entry, editable=True))

    def delete(self, request, entry_id):
        entry = self.my_entry(entry_id)
        if entry is None:
            return Response(ENTRY_NOT_FOUND, status=status.HTTP_404_NOT_FOUND)
        try:
            services.delete_entry(entry)
        except services.NutritionError as exc:
            return _error(exc)
        return Response(status=status.HTTP_204_NO_CONTENT)


class MyWaterView(MyNutritionView):
    def my_drinks(self):
        return self.her_rows(HydrationEntry.objects.filter(is_deleted=False))

    def my_drink(self, drink_id):
        pk = as_uuid(drink_id)
        if pk is None:
            return None
        return self.my_drinks().filter(pk=pk).select_related("pregnancy__patient__location").first()


class MyWaterListCreateView(MyWaterView):
    def get(self, request):
        """Her drinks on one day (default her today), the day's total and the reference."""
        pregnancy = self.her_pregnancy()
        if pregnancy is None:
            return Response(ENROLMENT_REQUIRED, status=status.HTTP_403_FORBIDDEN)
        day, error = parse_day(request.query_params.get("date"), field="date")
        if error:
            return error
        day = day or local_today(pregnancy)
        drinks = list(self.my_drinks().filter(pregnancy=pregnancy, log_date=day).order_by("created_at", "id"))
        editable = services.editable(pregnancy, day)
        return Response(
            {
                "date": day,
                "editable": editable,
                "total_ml": sum(d.amount_ml for d in drinks),
                "reference": water.reference_for(pregnancy),
                "reviewed_by_clinician": False,
                "drinks": [water_body(d, editable=editable) for d in drinks],
            }
        )

    def post(self, request):
        """Log one drink (today or yesterday). A replayed ``client_id`` answers the stored drink."""
        pregnancy = self.her_pregnancy()
        if pregnancy is None:
            return Response(ENROLMENT_REQUIRED, status=status.HTTP_403_FORBIDDEN)
        serializer = WaterCreateSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        data = serializer.validated_data
        try:
            entry, created = water.add_drink(
                pregnancy,
                by=request.user,
                day=data.get("date") or local_today(pregnancy),
                amount_ml=data["amount_ml"],
                drink=data["drink"],
                client_id=data.get("client_id"),
            )
        except services.NutritionError as exc:
            return _error(exc)
        body = {
            **water_body(entry, editable=not entry.is_deleted and services.editable(pregnancy, entry.log_date)),
            "sync_status": "created" if created else "duplicate",
        }
        return Response(body, status=status.HTTP_201_CREATED if created else status.HTTP_200_OK)


class MyWaterDetailView(MyWaterView):
    def get(self, request, drink_id):
        """One of her drinks."""
        entry = self.my_drink(drink_id)
        if entry is None:
            return Response(DRINK_NOT_FOUND, status=status.HTTP_404_NOT_FOUND)
        return Response(water_body(entry, editable=services.editable(entry.pregnancy, entry.log_date)))

    def patch(self, request, drink_id):
        """Change the amount or the kind of drink (today or yesterday)."""
        entry = self.my_drink(drink_id)
        if entry is None:
            return Response(DRINK_NOT_FOUND, status=status.HTTP_404_NOT_FOUND)
        serializer = WaterUpdateSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        try:
            entry = water.update_drink(entry, serializer.validated_data)
        except services.NutritionError as exc:
            return _error(exc)
        return Response(water_body(entry, editable=True))

    def delete(self, request, drink_id):
        """Remove a mistake (today or yesterday); the row stays, marked removed."""
        entry = self.my_drink(drink_id)
        if entry is None:
            return Response(DRINK_NOT_FOUND, status=status.HTTP_404_NOT_FOUND)
        try:
            water.delete_drink(entry)
        except services.NutritionError as exc:
            return _error(exc)
        return Response(status=status.HTTP_204_NO_CONTENT)


class MyWaterDaysView(MyWaterView):
    def get(self, request):
        """Her daily totals, newest first (default the last 7 days, at most 31)."""
        pregnancy = self.her_pregnancy()
        if pregnancy is None:
            return Response(ENROLMENT_REQUIRED, status=status.HTTP_403_FORBIDDEN)
        start, end, error = _range(request, local_today(pregnancy), default_days=DEFAULT_LOG_DAYS)
        if error:
            return error
        totals = water.totals_by_day(self.my_drinks().filter(pregnancy=pregnancy), start, end)
        empty = {"total_ml": 0, "drinks": 0}
        return Response(
            {
                "from": start,
                "to": end,
                "reference": water.reference_for(pregnancy),
                "reviewed_by_clinician": False,
                "days": [{"date": day, **totals.get(day, empty)} for day in water.days_between(start, end)],
            }
        )


class MyScoreView(MyNutritionView):
    def get(self, request):
        pregnancy = self.her_pregnancy()
        if pregnancy is None:
            return Response(ENROLMENT_REQUIRED, status=status.HTTP_403_FORBIDDEN)
        day, error = parse_day(request.query_params.get("date"), field="date")
        if error:
            return error
        day = day or local_today(pregnancy)
        context = services.context_for(pregnancy, day)
        score = services.day_score(pregnancy, day, context=context)
        return Response(_score_body(pregnancy, score, context, for_staff=False))


class MyScoreHistoryView(MyNutritionView):
    def get(self, request):
        pregnancy = self.her_pregnancy()
        if pregnancy is None:
            return Response(ENROLMENT_REQUIRED, status=status.HTTP_403_FORBIDDEN)
        start, end, error = _range(request, local_today(pregnancy), default_days=DEFAULT_LOG_DAYS)
        if error:
            return error
        days = services.days_scores(pregnancy, start, end)
        return Response(
            {
                "from": start,
                "to": end,
                "days": [
                    {k: d[k] for k in ("date", "status", "score", "complete", "entries_count", "meals_logged")}
                    for d in days
                ],
            }
        )


class MyPhotoUploadView(MyNutritionView):
    feature_key = "meal_photo_ai"

    parser_classes = [SafeMultiPartParser, SafeFormParser]
    throttle_classes = UPLOAD_THROTTLES

    def post(self, request):
        """Upload a meal photo. Stored unattached (it expires in 24 h unless she
        confirms); the recognition engine's estimate is in ``analysis``."""
        pregnancy = self.her_pregnancy()
        if pregnancy is None:
            return Response(ENROLMENT_REQUIRED, status=status.HTTP_403_FORBIDDEN)
        serializer = PhotoUploadSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        data = serializer.validated_data
        try:
            photo = services.store_photo(
                pregnancy,
                data["file"],
                by=request.user,
                day=data.get("date") or local_today(pregnancy),
                meal_slot=data.get("meal_slot") or "",
            )
        except UploadRejected as exc:
            return rejected(exc)
        except services.NutritionError as exc:
            return _error(exc)
        return Response(photo_body(photo), status=status.HTTP_201_CREATED)


class MyPhotoDetailView(MyNutritionView):
    feature_key = "meal_photo_ai"

    def get(self, request, photo_id):
        photo = self.my_photo(photo_id)
        if photo is None:
            return Response(PHOTO_NOT_FOUND, status=status.HTTP_404_NOT_FOUND)
        body = photo_body(photo)
        body["entries"] = [entry_body(e) for e in photo.entries.filter(is_deleted=False).order_by("created_at")]
        return Response(body)


class MyPhotoConfirmView(MyNutritionView):
    feature_key = "meal_photo_ai"

    def post(self, request, photo_id):
        photo = self.my_photo(photo_id)
        if photo is None:
            return Response(PHOTO_NOT_FOUND, status=status.HTTP_404_NOT_FOUND)
        serializer = PhotoConfirmSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        data = serializer.validated_data
        try:
            photo, entries = services.confirm_photo(
                photo, by=request.user, items=data["items"], meal_slot=data["meal_slot"], day=data.get("date")
            )
        except services.NutritionError as exc:
            return _error(exc)
        body = photo_body(photo)
        body["entries"] = [entry_body(e, editable=True) for e in entries]
        body["logged_totals"] = _entry_totals(entries)
        return Response(body)


def _entry_totals(entries) -> dict:
    """What was actually logged from this photo, summed the same way as the estimate."""
    items = [
        {
            "status": photo_analysis.ITEM_MATCHED if e.has_nutrients else photo_analysis.ITEM_TYPED,
            "nutrients": entry_body(e)["nutrients"],
        }
        for e in entries
    ]
    totals, incomplete = photo_analysis.totals(items)
    return {"totals": totals, "incomplete": incomplete}


class MyPhotoAnalyseView(MyNutritionView):
    feature_key = "meal_photo_ai"

    throttle_classes = UPLOAD_THROTTLES

    def post(self, request, photo_id):
        photo = self.my_photo(photo_id)
        if photo is None:
            return Response(PHOTO_NOT_FOUND, status=status.HTTP_404_NOT_FOUND)
        try:
            photo = services.rerun_analysis(photo)
        except services.NutritionError as exc:
            return _error(exc)
        return Response(photo_body(photo))


class MyPhotoEstimateView(MyNutritionView):
    feature_key = "meal_photo_ai"

    def post(self, request, photo_id):
        photo = self.my_photo(photo_id)
        if photo is None:
            return Response(PHOTO_NOT_FOUND, status=status.HTTP_404_NOT_FOUND)
        serializer = PhotoEstimateSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        try:
            estimate = services.estimate_items(serializer.validated_data["items"])
        except services.NutritionError as exc:
            return _error(exc)
        return Response({"photo_id": str(photo.pk), **estimate})


class MyPhotoDiscardView(MyNutritionView):
    feature_key = "meal_photo_ai"

    def post(self, request, photo_id):
        photo = self.my_photo(photo_id)
        if photo is None:
            return Response(PHOTO_NOT_FOUND, status=status.HTTP_404_NOT_FOUND)
        try:
            photo = services.discard_photo(photo, by=request.user)
        except services.NutritionError as exc:
            return _error(exc)
        return Response(photo_body(photo))


class MyPhotoFileLinkView(MyNutritionView):
    feature_key = "meal_photo_ai"

    def get(self, request, photo_id):
        photo = self.my_photo(photo_id)
        if photo is None or not photo.asset.has_file:
            return Response(PHOTO_NOT_FOUND, status=status.HTTP_404_NOT_FOUND)
        return Response(links.mint_link(photo.asset, request=request))


# ── Staff ─────────────────────────────────────────────────────────────────────


class NutritionLogView(FeatureGatedView, StaffScopedView):
    feature_key = "nutrition"

    def get(self, request, pregnancy_id):
        pregnancy = self.scoped_pregnancy(pregnancy_id)
        if pregnancy is None:
            return Response(PREGNANCY_NOT_FOUND, status=status.HTTP_404_NOT_FOUND)
        start, end, error = _range(request, local_today(pregnancy), default_days=DEFAULT_LOG_DAYS)
        if error:
            return error
        context = services.context_for(pregnancy, end)
        entries = (
            self.scope_to_organization(MealEntry.objects.filter(is_deleted=False))
            .filter(pregnancy=pregnancy, log_date__gte=start, log_date__lte=end)
            .order_by("log_date", "created_at", "id")
        )
        by_day: dict[date, list] = {}
        for entry in entries:
            by_day.setdefault(entry.log_date, []).append(entry)
        drinks = water.totals_by_day(
            self.scope_to_organization(HydrationEntry.objects.filter(is_deleted=False)).filter(pregnancy=pregnancy),
            start,
            end,
        )
        no_drinks = {"total_ml": 0, "drinks": 0}
        days = []
        day = end
        while day >= start:
            score = services.day_score(pregnancy, day, entries=by_day.get(day, []), context=context)
            days.append(
                {
                    **score,
                    "entries": [entry_body(e) for e in by_day.get(day, [])],
                    "water": drinks.get(day, no_drinks),
                }
            )
            day -= timedelta(days=1)
        logged = [d["score"] for d in days if d["score"] is not None]
        return Response(
            {
                "pregnancy_id": str(pregnancy.pk),
                "from": start,
                "to": end,
                "gestational_age": context["gestational_age"],
                "trimester": context["trimester"],
                "conditions": sorted(context["conditions"]),
                "condition_evidence": context["conditions"],
                "days_logged": len(logged),
                "average_score": round(sum(logged) / len(logged)) if logged else None,
                "reviewed_by_clinician": False,
                "water_reference": water.reference_for(pregnancy),
                "days": days,
            }
        )


class NutritionScoreView(FeatureGatedView, StaffScopedView):
    feature_key = "nutrition"

    def get(self, request, pregnancy_id):
        pregnancy = self.scoped_pregnancy(pregnancy_id)
        if pregnancy is None:
            return Response(PREGNANCY_NOT_FOUND, status=status.HTTP_404_NOT_FOUND)
        day, error = parse_day(request.query_params.get("date"), field="date")
        if error:
            return error
        day = day or local_today(pregnancy)
        context = services.context_for(pregnancy, day)
        entries = list(
            self.scope_to_organization(MealEntry.objects.filter(is_deleted=False)).filter(
                pregnancy=pregnancy, log_date=day
            )
        )
        score = services.day_score(pregnancy, day, entries=entries, context=context)
        return Response(_score_body(pregnancy, score, context, for_staff=True))
