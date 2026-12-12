from django.contrib import admin

from momcare_platform.core.patients.models import Patient, PatientConsent, PatientConsentEvent, Pregnancy


class PregnancyInline(admin.TabularInline):
    model = Pregnancy
    extra = 0
    fields = ["status", "lmp", "edd", "edd_source", "gravida", "para", "provider", "nurse", "care_manager"]
    show_change_link = True
    # Historical clinical fact — correctable, never removable.
    can_delete = False
    # An episode ends only through delivery.services.end_episode() (live-alert
    # check, band return, stamps); a new one needs the onboarding's first-visit
    # labs. Neither happens from here.
    readonly_fields = ["status"]

    def has_add_permission(self, request, obj=None):
        return False


@admin.register(Patient)
class PatientAdmin(admin.ModelAdmin):
    list_display = ["mrn", "full_name", "hospital", "phone", "app_account", "is_active", "created_at"]
    list_filter = ["is_active", "blood_group", "location__organization"]
    search_fields = ["mrn", "first_name", "last_name", "phone", "national_id"]
    readonly_fields = [
        "mrn",
        "created_at",
        "updated_at",
        # The deprecated mirror of her primary contact: only
        # patients/emergency_contacts.py writes it.
        "emergency_contact_name",
        "emergency_contact_phone",
        "emergency_contact_relation",
        "emergency_contact_email",
    ]
    inlines = [PregnancyInline]

    def get_readonly_fields(self, request, obj=None):
        fields = list(super().get_readonly_fields(request, obj))
        if obj is not None:
            # Her branch moving to another hospital fires the database's cascade
            # (readings, assessments, alerts follow) while her other rows stay:
            # a record split across two hospitals with no transfer. A move is a
            # transfer (transfers.services.accept_transfer).
            fields += ["location", "organization", "user"]
        return fields

    fieldsets = (
        ("Identity", {"fields": ("mrn", "first_name", "last_name", "date_of_birth")}),
        ("Contact", {"fields": ("phone", "national_id", "blood_group")}),
        (
            "Emergency contact",
            {
                "fields": (
                    "emergency_contact_name",
                    "emergency_contact_phone",
                    "emergency_contact_relation",
                    "emergency_contact_email",
                ),
            },
        ),
        ("Consent", {"fields": ("consent_date",)}),
        ("Placement", {"fields": ("location", "organization", "user")}),
        ("Status", {"fields": ("is_active", "deactivated_at", "deactivation_reason")}),
        ("Timestamps", {"fields": ("created_at", "updated_at")}),
    )

    @admin.display(description="Hospital", ordering="location__organization__name")
    def hospital(self, obj: Patient):
        return obj.location.organization

    @admin.display(boolean=True, description="App account")
    def app_account(self, obj: Patient) -> bool:
        return obj.has_app_account

    def has_delete_permission(self, request, obj=None):
        # Clinical records are deactivated, never erased.
        return False


@admin.register(Pregnancy)
class PregnancyAdmin(admin.ModelAdmin):
    list_display = ["patient", "status", "gestational_age_display", "edd", "edd_source", "provider"]
    list_filter = ["status", "edd_source", *Pregnancy.FACTOR_FIELDS]
    search_fields = ["patient__mrn", "patient__first_name", "patient__last_name"]
    readonly_fields = [
        "gestational_age_display",
        "created_at",
        "updated_at",
        # The episode's state changes only through its services: end_episode()
        # (live-alert check, band return, stamps) and the 48-hour watch set by
        # resolving an alert; a new patient would fire the hot tables' cascade.
        "patient",
        "status",
        "outcome_date",
        "watch_until",
        "discharged_at",
        "discharged_by",
        "discharge_reason",
        "discharge_note",
    ]

    def has_add_permission(self, request):
        return False

    def has_delete_permission(self, request, obj=None):
        return False


class _ReadOnlyAdmin(admin.ModelAdmin):
    """Consents change only through record_consent(), which writes the history
    row too; an admin edit would change the answer with no history."""

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    def has_delete_permission(self, request, obj=None):
        return False


@admin.register(PatientConsent)
class PatientConsentAdmin(_ReadOnlyAdmin):
    list_display = ["purpose", "status", "patient", "user", "organization", "text_version", "changed_at"]
    list_filter = ["purpose", "status", "recorded_via"]


@admin.register(PatientConsentEvent)
class PatientConsentEventAdmin(_ReadOnlyAdmin):
    list_display = ["purpose", "previous_status", "status", "organization", "recorded_via", "created_at"]
    list_filter = ["purpose", "status", "recorded_via"]
