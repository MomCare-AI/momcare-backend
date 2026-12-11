"""Her daily food log (Phase 14, MC-020).

``MealEntry`` is one food she said she ate: which day (her local calendar day),
which meal, what food and how much. The nutrient numbers are a **snapshot
taken by the server** when she logged it -- from the food table or the food
provider, multiplied by her portion -- never numbers the app sent. A food she
typed that no table knows keeps every nutrient ``NULL``: unknown, never 0, so
it can never make a day look better than it was.

``MealPhoto`` is one meal photo and its "We think this is..., is this
correct?" step (the engine's estimate is in ``analysis``; nutrients there
come from the food tables, never from the engine). The photo is an unattached ``MediaAsset`` until she confirms;
on confirm it is kept only with her ``document_storage`` consent, otherwise its
bytes are removed at once (the Phase 6 pre-fill rule, D22). Nothing a
recognition engine suggested becomes an entry until she confirms it.

``HydrationEntry`` (11 Dec 2026) is one drink she logged: which day, how many
millilitres, what kind of drink. Arithmetic only -- a day's total beside a
cited population reference (``requirements.water_reference()``); never scored,
never an alert, never a reading.

Tenancy: all three carry ``organization`` (copied from her patient: the RLS path and
the scoping lookup). Enrolment is required to log (D18), so it is never NULL.
Entries are soft-deleted (she may remove a mistake today or yesterday); the
row stays.
"""

from __future__ import annotations

from django.conf import settings
from django.db import models

from momcare_platform.core.common.models import TimeStampedModel, UUIDPrimaryKeyModel

MEAL_BREAKFAST = "breakfast"
MEAL_LUNCH = "lunch"
MEAL_DINNER = "dinner"
MEAL_SNACK = "snack"
MEAL_SLOT_CHOICES = [
    (MEAL_BREAKFAST, "Breakfast"),
    (MEAL_LUNCH, "Lunch"),
    (MEAL_DINNER, "Dinner"),
    (MEAL_SNACK, "Snack"),
]

# The nutrients every entry carries (per entry, already multiplied by her portion).
NUTRIENT_FIELDS = (
    "energy_kcal",
    "protein_g",
    "carbohydrate_g",
    "fat_g",
    "fibre_g",
    "calcium_mg",
    "iron_mg",
    "sodium_mg",
)


def _nutrient():
    return models.DecimalField(max_digits=9, decimal_places=2, null=True, blank=True)


class MealPhoto(UUIDPrimaryKeyModel, TimeStampedModel):
    STATUS_AWAITING = "awaiting_confirmation"
    STATUS_CONFIRMED = "confirmed"
    STATUS_DISCARDED = "discarded"
    STATUS_CHOICES = [
        (STATUS_AWAITING, "Waiting for her to confirm"),
        (STATUS_CONFIRMED, "Confirmed"),
        (STATUS_DISCARDED, "Discarded"),
    ]

    # The photo analysis ("We think this is..."): not run (engine "none"),
    # waiting for her ai_meal_recognition consent, queued, done or failed.
    ANALYSIS_NOT_RUN = "not_run"
    ANALYSIS_CONSENT_REQUIRED = "consent_required"
    ANALYSIS_PENDING = "pending"
    ANALYSIS_DONE = "done"
    ANALYSIS_FAILED = "failed"
    ANALYSIS_CHOICES = [
        (ANALYSIS_NOT_RUN, "Not run"),
        (ANALYSIS_CONSENT_REQUIRED, "Needs her consent"),
        (ANALYSIS_PENDING, "Running"),
        (ANALYSIS_DONE, "Done"),
        (ANALYSIS_FAILED, "Failed"),
    ]

    organization = models.ForeignKey("organization.Organization", on_delete=models.PROTECT, related_name="+")
    patient = models.ForeignKey("patients.Patient", on_delete=models.PROTECT, related_name="meal_photos")
    pregnancy = models.ForeignKey("patients.Pregnancy", on_delete=models.PROTECT, related_name="meal_photos")
    asset = models.ForeignKey("media.MediaAsset", on_delete=models.PROTECT, related_name="meal_photos")
    status = models.CharField(max_length=24, choices=STATUS_CHOICES, default=STATUS_AWAITING, db_index=True)
    # Which recognition engine looked at it ("none" = nobody guessed) and what
    # it suggested: [{food_code, name, confidence}]. Suggestions only -- she
    # picks what she ate.
    engine = models.CharField(max_length=20)
    suggestions = models.JSONField(default=list, blank=True)
    analysis_status = models.CharField(max_length=20, choices=ANALYSIS_CHOICES, default=ANALYSIS_NOT_RUN)
    # {items: [{name, estimated_grams, confidence, status, matched_food, grams,
    # nutrients}], model, analysed_at, failure}: names and grams from the engine,
    # every nutrient from the food tables (photo_analysis). Totals are computed
    # on read from the items.
    analysis = models.JSONField(default=dict, blank=True)
    meal_slot = models.CharField(max_length=10, choices=MEAL_SLOT_CHOICES, blank=True)
    log_date = models.DateField()
    photo_kept = models.BooleanField(default=False)
    decided_at = models.DateTimeField(null=True, blank=True)
    uploaded_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+")

    class Meta:
        ordering = ["-created_at"]
        indexes = [models.Index(fields=["pregnancy", "-created_at"])]

    def __str__(self) -> str:
        return f"Meal photo {self.pk} ({self.status})"


class MealEntry(UUIDPrimaryKeyModel, TimeStampedModel):
    SOURCE_SEARCH = "search"
    SOURCE_TYPED = "typed"
    SOURCE_PHOTO = "photo"
    SOURCE_CHOICES = [
        (SOURCE_SEARCH, "Picked from food search"),
        (SOURCE_TYPED, "Typed by her"),
        (SOURCE_PHOTO, "Confirmed from a meal photo"),
    ]

    PROVIDER_LOCAL = "local"
    PROVIDER_FATSECRET = "fatsecret"
    PROVIDER_USDA_FDC = "usda_fdc"
    PROVIDER_PK_DISHES = "pk_dishes"
    PROVIDER_NONE = "none"
    PROVIDER_CHOICES = [
        (PROVIDER_LOCAL, "Local food table (USDA SR28)"),
        (PROVIDER_PK_DISHES, "South Asian dish table (INDB 2024)"),
        (PROVIDER_FATSECRET, "FatSecret"),
        (PROVIDER_USDA_FDC, "USDA FoodData Central"),
        (PROVIDER_NONE, "No food table (typed)"),
    ]

    organization = models.ForeignKey("organization.Organization", on_delete=models.PROTECT, related_name="+")
    patient = models.ForeignKey("patients.Patient", on_delete=models.PROTECT, related_name="meal_entries")
    pregnancy = models.ForeignKey("patients.Pregnancy", on_delete=models.PROTECT, related_name="meal_entries")
    log_date = models.DateField()
    meal_slot = models.CharField(max_length=10, choices=MEAL_SLOT_CHOICES)
    source = models.CharField(max_length=10, choices=SOURCE_CHOICES)
    provider = models.CharField(max_length=10, choices=PROVIDER_CHOICES)
    # The provider's own id for the food and serving ("" when typed).
    food_ref = models.CharField(max_length=64, blank=True)
    serving_ref = models.CharField(max_length=64, blank=True)
    food_name = models.CharField(max_length=200)
    serving_description = models.CharField(max_length=120, blank=True)
    serving_grams = models.DecimalField(max_digits=8, decimal_places=2, null=True, blank=True)
    servings = models.DecimalField(max_digits=5, decimal_places=2, default=1)
    note = models.CharField(max_length=300, blank=True)

    energy_kcal = _nutrient()
    protein_g = _nutrient()
    carbohydrate_g = _nutrient()
    fat_g = _nutrient()
    fibre_g = _nutrient()
    calcium_mg = _nutrient()
    iron_mg = _nutrient()
    sodium_mg = _nutrient()

    photo = models.ForeignKey(MealPhoto, on_delete=models.PROTECT, null=True, blank=True, related_name="entries")
    logged_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+")
    is_deleted = models.BooleanField(default=False)
    deleted_at = models.DateTimeField(null=True, blank=True)
    # Her app's id for a food she logged (optional, core/common/sync.py rule): an
    # offline retry answers the stored entry instead of counting the food twice.
    client_id = models.UUIDField(null=True, blank=True)

    class Meta:
        ordering = ["log_date", "created_at"]
        indexes = [
            models.Index(fields=["pregnancy", "log_date"]),
            models.Index(fields=["organization", "log_date"]),
        ]
        constraints = [
            models.UniqueConstraint(
                fields=["pregnancy", "client_id"],
                condition=models.Q(client_id__isnull=False),
                name="one_meal_entry_per_client_id",
            ),
        ]

    def __str__(self) -> str:
        return f"{self.food_name} on {self.log_date} ({self.meal_slot})"

    @property
    def has_nutrients(self) -> bool:
        return any(getattr(self, field) is not None for field in NUTRIENT_FIELDS)


DRINK_WATER = "water"
DRINK_MILK = "milk"
DRINK_LASSI = "lassi"
DRINK_TEA_COFFEE = "tea_coffee"
DRINK_JUICE = "juice"
DRINK_SOUP = "soup"
DRINK_OTHER = "other"
DRINK_CHOICES = [
    (DRINK_WATER, "Water"),
    (DRINK_MILK, "Milk"),
    (DRINK_LASSI, "Lassi"),
    (DRINK_TEA_COFFEE, "Tea or coffee"),
    (DRINK_JUICE, "Juice"),
    (DRINK_SOUP, "Soup"),
    (DRINK_OTHER, "Other drink"),
]
# One drink: a sip is not worth a row, two litres in one go is already a lot.
WATER_MIN_ML = 10
WATER_MAX_ML = 2000
# A day's total above this is refused as a typing slip (about three times
# the reference for breastfeeding); the reference is not a limit.
WATER_DAY_MAX_ML = 10000


class HydrationEntry(UUIDPrimaryKeyModel, TimeStampedModel):
    """One drink she logged (her water log). Soft-deleted, like a food entry."""

    organization = models.ForeignKey("organization.Organization", on_delete=models.PROTECT, related_name="+")
    patient = models.ForeignKey("patients.Patient", on_delete=models.PROTECT, related_name="hydration_entries")
    pregnancy = models.ForeignKey("patients.Pregnancy", on_delete=models.PROTECT, related_name="hydration_entries")
    log_date = models.DateField()
    amount_ml = models.PositiveIntegerField()
    drink = models.CharField(max_length=12, choices=DRINK_CHOICES, default=DRINK_WATER)
    # Offline replay key (``core/common/sync.py``): the same client_id twice is
    # the stored row, never a second drink.
    client_id = models.UUIDField(null=True, blank=True)
    logged_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+")
    is_deleted = models.BooleanField(default=False)
    deleted_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ["log_date", "created_at"]
        indexes = [
            models.Index(fields=["pregnancy", "log_date"]),
            models.Index(fields=["organization", "log_date"]),
        ]
        constraints = [
            models.UniqueConstraint(
                fields=["pregnancy", "client_id"],
                condition=models.Q(client_id__isnull=False),
                name="one_hydration_entry_per_client_id",
            ),
            models.CheckConstraint(
                condition=models.Q(amount_ml__gte=WATER_MIN_ML, amount_ml__lte=WATER_MAX_ML),
                name="hydration_entry_amount_in_range",
            ),
        ]

    def __str__(self) -> str:
        return f"{self.amount_ml} ml {self.drink} on {self.log_date}"
