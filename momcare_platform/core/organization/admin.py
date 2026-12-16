from django import forms
from django.contrib import admin, messages
from django.utils.html import format_html

from momcare_platform.core.organization import review
from momcare_platform.core.organization.models import (
    AuditLog,
    Organization,
    OrganizationDeactivationRequest,
    OrganizationDecision,
)


def _platform_services():
    # Function-local: platform_admin's models import this app's models, and
    # admin modules load during app registry population.
    from momcare_platform.core.platform_admin import services  # noqa: PLC0415

    return services


class OrganizationAdminForm(forms.ModelForm):
    """A status change made on the edit page goes through the same rules as
    the console (Phase 9, ``organization/review.py``): only an allowed
    transition, and reject/suspend only with a reason written in the review
    note for this decision."""

    class Meta:
        model = Organization
        fields = "__all__"  # noqa: DJ007 - the admin's fieldsets choose what is shown

    def clean(self):
        cleaned = super().clean() or {}
        if self.instance.pk is None or "status" not in self.changed_data:
            return cleaned
        old, new = str(self.initial.get("status") or ""), str(cleaned.get("status") or "")
        action = review.action_for(old, new)
        if action is None:
            raise forms.ValidationError(
                {
                    "status": f"A hospital that is {old} cannot be moved to {new}. Allowed: "
                    f"{', '.join(review.available_actions(old)) or 'nothing (a rejected applicant re-applies)'}."
                }
            )
        note = (cleaned.get("review_note") or "").strip()
        if action in review.REASON_REQUIRED and (not note or note == (self.initial.get("review_note") or "").strip()):
            raise forms.ValidationError({"review_note": "Write the reason for this decision in the review note."})
        self.decision_action = action
        return cleaned


@admin.register(Organization)
class OrganizationAdmin(admin.ModelAdmin):
    """Review queue for hospital applications.

    Approval is a human decision: verify the hospital's details, call it on a
    number sourced independently of the form, then record what was checked in
    ``review_note``.
    """

    list_display = [
        "name",
        "license_number",
        "status_badge",
        "city",
        "owner",
        "is_active",
        "created_at",
    ]
    list_filter = ["status", "is_active", "country"]
    search_fields = ["name", "email", "phone", "license_number"]
    ordering = ["status", "-created_at"]
    # Access is changed only through the audited actions below (review batch 43:
    # ticking is_active here saved with no audit row and no deactivated_* stamp).
    readonly_fields = [
        "created_at",
        "updated_at",
        "reviewed_at",
        "reviewed_by",
        "is_active",
        "deactivated_at",
        "deactivation_reason",
    ]
    form = OrganizationAdminForm
    # Reject and suspend need a written reason, which a bulk action cannot
    # ask for: they are made on the hospital's own page (status + review
    # note), or in the platform console.
    actions = [
        "approve_hospitals",
        "lift_suspensions",
        "deactivate_hospitals",
        "reactivate_hospitals",
    ]

    def get_actions(self, request, *args, **kwargs):
        """Drop Django's bulk delete — tenants are soft-deleted, never erased.

        A hospital row anchors its users, patients and audit log; destroying it
        would take the audit trail with it. Use Reject or Suspend to block
        access, or Deactivate to retire a hospital.

        ``*args, **kwargs`` rather than matching Django's exact signature here:
        newer Django versions added an ``action_location`` parameter, and
        accepting anything keeps this compatible across versions without
        depending on a type only django-stubs defines.
        """
        actions = super().get_actions(request, *args, **kwargs)
        actions.pop("delete_selected", None)
        return actions

    def has_delete_permission(self, request, obj=None):
        return False

    fieldsets = (
        (
            "Review",
            {
                "fields": ("status", "reviewed_by", "reviewed_at", "review_note"),
                "description": (
                    "Verify the hospital's details, and confirm by phoning a number you "
                    "sourced independently — not the one typed into the form. Record what "
                    "you checked in the note."
                ),
            },
        ),
        ("Licensing", {"fields": ("license_number", "license_image")}),
        ("Identity", {"fields": ("name", "owner", "logo")}),
        ("Contact", {"fields": ("email", "phone")}),
        ("Address", {"fields": ("address_line1", "address_line2", "city", "state", "postal_code", "country")}),
        ("Settings", {"fields": ("timezone", "date_format", "established_date")}),
        ("Deactivation", {"fields": ("is_active", "deactivated_at", "deactivation_reason")}),
        ("Timestamps", {"fields": ("created_at", "updated_at")}),
    )

    @admin.display(description="Status", ordering="status")
    def status_badge(self, obj: Organization) -> str:
        colors = {
            Organization.STATUS_PENDING: "#b45309",
            Organization.STATUS_APPROVED: "#15803d",
            Organization.STATUS_REJECTED: "#b91c1c",
            Organization.STATUS_SUSPENDED: "#6b7280",
        }
        return format_html(
            '<b style="color:{}">{}</b>',
            colors.get(obj.status, "#000"),
            obj.get_status_display(),
        )

    def save_model(self, request, obj, form, change):
        """A status change from the edit form is a review decision: save the
        rest of the form with the *old* status, then decide through the same
        service the console calls (rules, stamp, email, history, audit)."""
        action = getattr(form, "decision_action", None)
        if action:
            note = obj.review_note
            obj.status = form.initial["status"]
            obj.review_note = form.initial.get("review_note") or ""
        super().save_model(request, obj, form, change)
        if action:
            _platform_services().decide_hospital(obj, action, by=request.user, note=note, request=request)

    def _review(self, request, queryset, action: str, verb: str) -> None:
        done, refused = 0, []
        for org in queryset:
            try:
                _platform_services().decide_hospital(org, action, by=request.user, request=request)
            except review.ReviewRefused as exc:
                refused.append(f"{org.name}: {exc}")
                continue
            done += 1
        if done:
            self.message_user(request, f"{done} hospital(s) {verb}.", messages.SUCCESS)
        for line in refused:
            self.message_user(request, line, messages.WARNING)

    @admin.action(description="Approve selected hospitals (grants tenant access)")
    def approve_hospitals(self, request, queryset):
        self._review(request, queryset, review.APPROVE, "approved")

    @admin.action(description="Lift the suspension of selected hospitals")
    def lift_suspensions(self, request, queryset):
        self._review(request, queryset, review.REACTIVATE, "reactivated")

    @admin.action(description="Deactivate selected hospitals (retires platform access)")
    def deactivate_hospitals(self, request, queryset):
        count = 0
        for org in queryset:
            _platform_services().set_hospital_access(
                org, active=False, by=request.user, reason="Deactivated via admin.", request=request
            )
            count += 1
        self.message_user(request, f"{count} hospital(s) deactivated.", messages.SUCCESS)

    @admin.action(description="Reactivate selected hospitals")
    def reactivate_hospitals(self, request, queryset):
        count = 0
        for org in queryset:
            _platform_services().set_hospital_access(org, active=True, by=request.user, request=request)
            count += 1
        self.message_user(request, f"{count} hospital(s) reactivated.", messages.SUCCESS)


@admin.register(OrganizationDeactivationRequest)
class OrganizationDeactivationRequestAdmin(admin.ModelAdmin):
    """A hospital's own asks to close their account — reviewed the same way
    an application is: read the reason, decide, record it."""

    list_display = ["organization", "status_badge", "requested_by", "created_at", "reviewed_at"]
    list_filter = ["status", "created_at"]
    search_fields = ["organization__name", "reason"]
    ordering = ["status", "-created_at"]
    readonly_fields = [
        "organization",
        "requested_by",
        "reason",
        "created_at",
        "updated_at",
        "reviewed_by",
        "reviewed_at",
        # Decided only through the two actions (decide_deactivation_request
        # deactivates the hospital and writes the audit row).
        "status",
        "review_note",
    ]
    actions = ["approve_requests", "dismiss_requests"]

    def has_add_permission(self, request):
        # Only a hospital can create one, through its own portal.
        return False

    def has_delete_permission(self, request, obj=None):
        # The record of what was asked, and what was decided, is the point.
        return False

    @admin.display(description="Status", ordering="status")
    def status_badge(self, obj: OrganizationDeactivationRequest) -> str:
        colors = {
            OrganizationDeactivationRequest.STATUS_PENDING: "#b45309",
            OrganizationDeactivationRequest.STATUS_APPROVED: "#b91c1c",
            OrganizationDeactivationRequest.STATUS_DISMISSED: "#6b7280",
        }
        return format_html(
            '<b style="color:{}">{}</b>',
            colors.get(obj.status, "#000"),
            obj.get_status_display(),
        )

    @admin.action(description="Approve selected requests (deactivates the hospital)")
    def approve_requests(self, request, queryset):
        count = 0
        for deactivation_request in queryset.filter(status=OrganizationDeactivationRequest.STATUS_PENDING):
            _platform_services().decide_deactivation_request(
                deactivation_request, True, by=request.user, request=request
            )
            count += 1
        self.message_user(
            request, f"{count} request(s) approved; those hospitals are now deactivated.", messages.SUCCESS
        )

    @admin.action(description="Dismiss selected requests (hospital stays active)")
    def dismiss_requests(self, request, queryset):
        count = 0
        for deactivation_request in queryset.filter(status=OrganizationDeactivationRequest.STATUS_PENDING):
            _platform_services().decide_deactivation_request(
                deactivation_request, False, by=request.user, request=request
            )
            count += 1
        self.message_user(request, f"{count} request(s) dismissed.", messages.SUCCESS)


@admin.register(AuditLog)
class AuditLogAdmin(admin.ModelAdmin):
    """A compliance trail, read-only by design.

    ``AuditLog.Meta.default_permissions`` already omits "change" and
    "delete" at the permission-object level; the explicit overrides below
    remove the corresponding admin UI too, so there is no button that would
    404 or silently no-op. Writing happens exactly once, from
    ``AuditLogMiddleware``, on every PHI-touching request — never from here.
    """

    list_display = ["timestamp", "user", "action", "resource", "resource_id", "ip_address"]
    list_filter = ["action", "resource", "timestamp"]
    search_fields = ["user__email", "resource_id", "endpoint"]
    date_hierarchy = "timestamp"
    ordering = ["-timestamp"]

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    def has_delete_permission(self, request, obj=None):
        return False


@admin.register(OrganizationDecision)
class OrganizationDecisionAdmin(admin.ModelAdmin):
    """The review history (Phase 9). Append-only: no add, change or delete."""

    list_display = ["created_at", "organization", "action", "from_status", "to_status", "decided_by_email"]
    list_filter = ["action", "to_status"]
    search_fields = ["organization__name", "decided_by_email", "note"]
    ordering = ["-created_at"]

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    def has_delete_permission(self, request, obj=None):
        return False
