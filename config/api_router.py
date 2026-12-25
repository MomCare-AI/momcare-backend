from django.conf import settings
from django.urls import re_path
from rest_framework.routers import DefaultRouter, SimpleRouter

from momcare_platform.core.ai.api.views import PatientAISummaryView
from momcare_platform.core.billing.api.console_views import (
    AccountPlusView,
    HospitalPlusView,
    HospitalSubscriptionView,
    InvoiceActionView,
    InvoiceDetailView,
    InvoiceFileLinkView,
    InvoiceListView,
    PlanDetailView,
    PlanListView,
    UsageView,
)
from momcare_platform.core.billing.api.views import (
    MyInvoiceDetailView,
    MyInvoiceFileLinkView,
    MyInvoiceListView,
    MySubscriptionView,
)
from momcare_platform.core.bulk_import.api.views import (
    ImportDetailView,
    ImportListCreateView,
    ImportReportView,
    ImportRunView,
    TemplateListView,
    TemplateView,
)
from momcare_platform.core.common.programs import iter_programs
from momcare_platform.core.content.api.meta_views import ConsentTextListView, CrisisHelplineView
from momcare_platform.core.content.api.views import (
    ContentApproveView,
    ContentAudioUploadView,
    ContentKeyDetailView,
    ContentPreviewView,
    ContentPublishView,
    ContentRejectView,
    ContentRetireView,
    ContentSubmitView,
    ContentTypeListView,
    ContentVersionDetailView,
    ContentVersionListView,
)
from momcare_platform.core.geo.api.views import AdminAreaListView, CountryListView, ValidationRulesView
from momcare_platform.core.locations.api.views import (
    LocationAssignmentStatusView,
    LocationCoordinatesView,
    LocationDeactivateView,
    LocationDetailView,
    LocationListCreateView,
    LocationMovePatientsView,
    LocationPatientsView,
    LocationReactivateView,
)
from momcare_platform.core.media.api.views import (
    DocumentDetailView,
    DocumentFileLinkView,
    DocumentListCreateView,
    ExtractionCreateView,
    ExtractionDetailView,
    MyProfileExtractionCreateView,
    MyProfileExtractionDetailView,
)
from momcare_platform.core.monitoring.api.views import (
    ClinicalTagDetailView,
    ClinicalTagListCreateView,
    MonitoringNoteDetailView,
    MonitoringNoteEnhanceView,
    MonitoringSessionDetailView,
    NoteTemplateDetailView,
    NoteTemplateListCreateView,
    PatientMonitoringNotesView,
    PatientMonitoringSessionsView,
    PatientMonitoringView,
    PatientStatusDetailView,
    PatientStatusListCreateView,
    StatusLabelDetailView,
    StatusLabelListCreateView,
)
from momcare_platform.core.ngo.api.console_views import (
    NgoDecisionView,
    NgoDetailView,
    NgoDocumentDecisionView,
    NgoDocumentFileLinkView,
    NgoInfoRequestView,
    NgoListView,
)
from momcare_platform.core.ngo.api.views import (
    MemberActionView,
    MemberDetailView,
    MemberListView,
    NgoApplicationView,
    NgoDirectoryView,
    NgoProfileView,
    NgoSettingsView,
    ServiceAreaDetailView,
    ServiceAreaListView,
)
from momcare_platform.core.notifications.api.push_views import MyPushDevicesView
from momcare_platform.core.notifications.api.views import (
    MyNotificationDeleteView,
    MyNotificationListView,
    MyNotificationMarkAllReadView,
    MyNotificationMarkReadView,
    MyNotificationUnreadCountView,
    NgoNotificationListView,
    NgoNotificationMarkAllReadView,
    NgoNotificationMarkReadView,
    NgoNotificationPreferenceView,
    NgoNotificationUnreadCountView,
    NotificationListView,
    NotificationMarkAllReadView,
    NotificationMarkReadView,
    NotificationPreferenceView,
    NotificationUnreadCountView,
)
from momcare_platform.core.organization.api.feature_views import MyFeaturesView
from momcare_platform.core.organization.api.views import (
    MyOrganizationView,
    OrganizationAuditLogView,
    OrganizationConfidenceThresholdView,
    OrganizationDeactivationRequestView,
    OrganizationLicenseImageView,
)
from momcare_platform.core.patients.api.consent_views import (
    MyConsentDetailView,
    MyConsentListView,
    PatientConsentHistoryView,
    PatientConsentListView,
)
from momcare_platform.core.patients.api.emergency_contact_views import (
    MyEmergencyContactDetailView,
    MyEmergencyContactListView,
    PatientEmergencyContactDetailView,
    PatientEmergencyContactListView,
)
from momcare_platform.core.patients.api.views import (
    HospitalDirectoryView,
    JoinRequestDetailView,
    JoinRequestRejectView,
    JoinRequestReviewView,
    JoinRequestWithdrawView,
    MyProfileView,
    PatientDashboardKpisView,
    PatientDeactivateView,
    PatientDetailView,
    PatientJoinRequestView,
    PatientListCreateView,
    PatientQuickLookupKpisView,
    PatientReactivateView,
    PatientWorklistView,
    PregnancyDetailView,
    PregnancyListCreateView,
    PregnancyPrefillView,
)
from momcare_platform.core.platform_admin.api.admin_views import (
    ActivityExportView,
    AIUsageView,
    AuthEventListView,
    ConsentComplianceView,
    IpRuleDetailView,
    IpRuleListView,
    RetentionDetailView,
    RetentionListView,
    SecurityOverviewView,
)
from momcare_platform.core.platform_admin.api.console_views import (
    AccountActionView,
    AccountDetailView,
    AccountListView,
    ActivityListView,
    ApplicationListView,
    DeactivationRequestDecisionView,
    DeactivationRequestDetailView,
    DeactivationRequestListView,
    HospitalDecisionView,
    HospitalDetailView,
    HospitalLicenseImageView,
    HospitalListView,
    OrganizationDirectoryView,
    OverviewView,
    PlatformSettingsView,
    SystemHealthView,
)
from momcare_platform.core.platform_admin.api.feature_views import (
    FeatureCatalogueView,
    HospitalFeatureListView,
    HospitalFeatureSwitchView,
)
from momcare_platform.core.platform_admin.api.views import (
    AIAvailableModelsView,
    AIProviderConfigView,
    AISummaryTemplateActivateView,
    AISummaryTemplateDeactivateView,
    AISummaryTemplateEnhanceView,
    AISummaryTemplateListCreateView,
)
from momcare_platform.core.staff.api.views import (
    SecondaryProviderDetailView,
    SecondaryProviderListCreateView,
    StaffAssignmentStatusView,
    StaffAuditReportView,
    StaffDeactivateView,
    StaffListView,
    StaffProfileView,
    StaffReactivateView,
    StaffResendInviteView,
)
from momcare_platform.core.support.api.console_views import (
    ConsoleAnnouncementDetailView,
    ConsoleAnnouncementListView,
    ConsoleAnnouncementPublishView,
    ConsoleAnnouncementWithdrawView,
    ConsoleTicketAssignView,
    ConsoleTicketDetailView,
    ConsoleTicketListView,
    ConsoleTicketMessageView,
    ConsoleTicketRedactView,
    ConsoleTicketStatusView,
    PlatformNotificationListView,
    PlatformNotificationMarkAllReadView,
    PlatformNotificationMarkReadView,
    PlatformNotificationUnreadCountView,
)
from momcare_platform.core.support.api.views import (
    AnnouncementDismissView,
    AnnouncementListView,
    TicketCloseView,
    TicketDetailView,
    TicketListCreateView,
    TicketMessageView,
)
from momcare_platform.core.users.api.app_views import AppConfigView
from momcare_platform.core.users.api.auth import (
    ForgotPasswordView,
    LoginView,
    LogoutView,
    MeView,
    PasswordChangeView,
    PatientRegisterView,
    RefreshView,
    RegisterView,
    ResendPatientVerificationView,
    ResetPasswordView,
    VerifyPatientEmailView,
    VerifyResetTokenView,
)
from momcare_platform.core.users.api.mfa_views import (
    MFAConfirmView,
    MFADisableView,
    MFARecoveryCodesView,
    MFASetupView,
    MFAStatusView,
    MFAVerifyView,
)
from momcare_platform.core.users.api.session_views import (
    MySessionListView,
    MySessionRevokeAllView,
    MySessionRevokeView,
)
from momcare_platform.modules.pregnancy.adherence.api.views import (
    ComplianceTimelineView,
    ExerciseLogListView,
    MedicationScheduleView,
    MyDoseConfirmView,
    MyDoseListView,
    MyExerciseLogView,
    MyExerciseView,
    MyScheduleListView,
)
from momcare_platform.modules.pregnancy.alerts.api.views import (
    AcknowledgePresenceView,
    AlertAcknowledgeView,
    AlertDetailView,
    AlertListView,
    AlertResolveView,
    MyAlertListView,
)
from momcare_platform.modules.pregnancy.appointments.api.views import (
    AppointmentCancelView,
    AppointmentDetailView,
    AppointmentJoinView,
    AppointmentListCreateView,
    AppointmentNoShowView,
    AppointmentRescheduleView,
    AppointmentTodayView,
    AvailabilitySlotBulkCreateView,
    AvailabilitySlotDetailView,
    AvailabilitySlotListCreateView,
    MyAppointmentCancelView,
    MyAppointmentDetailView,
    MyAppointmentJoinView,
    MyAppointmentListCreateView,
    MyAppointmentRescheduleView,
    MyAvailableSlotsView,
)
from momcare_platform.modules.pregnancy.assistant.api.views import MyAssistantAskView, MyAssistantView

# Config wiring is allowed to import modules.pregnancy directly: routes are
# mounted explicitly here, by name, rather than through the ProgramSpec
# self-registration in core/common/programs.py — a deliberate call kept even
# after alerts/monitoring moved out of core (see CLAUDE.md's "structural
# divergence" section and the `project wiring must not hard-import modules`
# entry in pyproject.toml, updated the same day this moved).
from momcare_platform.modules.pregnancy.bands.api.views import (
    HospitalBandApplicationView,
    MyBandApplicationView,
    NgoApplicationActionView,
    NgoApplicationDetailView,
    NgoApplicationListView,
    NgoBandActionView,
    NgoBandDetailView,
    NgoBandListView,
    NgoDashboardView,
    NgoHospitalPickerView,
    NgoTaskCompleteView,
    NgoTaskDetailView,
    NgoTaskListView,
)
from momcare_platform.modules.pregnancy.care_plans.api.views import (
    AdjustmentCreateView,
    AdjustmentDetailView,
    AllergiesConditionsView,
    CarePlanDetailView,
    CarePlanListView,
    CurrentCarePlanView,
    CurrentExerciseView,
    CurrentMedicationsView,
    CurrentNotesView,
    CurrentNutritionView,
    FinalizeView,
    MedicationCreateView,
    MedicationDetailView,
    MyCarePlanDetailView,
    MyCarePlanListView,
    NoteCreateView,
    NoteDetailView,
    PreferenceApproveView,
    PreferenceDeactivateView,
    PreferenceDetailView,
    PreferenceListView,
    PreferenceRejectView,
    ReopenView,
    ReviewView,
)
from momcare_platform.modules.pregnancy.clinical_tasks.api.views import (
    HandoverAcknowledgeView,
    HandoverDetailView,
    HandoverListCreateView,
    HandoverPrefillView,
    HandoverSubmitView,
    TaskCancelView,
    TaskCompleteView,
    TaskDetailView,
    TaskListCreateView,
)
from momcare_platform.modules.pregnancy.community.api.camp_views import (
    CampScreeningListView,
    CampScreeningSummaryView,
)
from momcare_platform.modules.pregnancy.community.api.field_views import (
    FieldBootstrapView,
    FieldChangesView,
    FieldHospitalListView,
    FieldMemberLinkCodeView,
    FieldReferralDetailView,
    FieldReferralListView,
    FieldSyncView,
)
from momcare_platform.modules.pregnancy.community.api.her_views import (
    MyCommunityConsentView,
    MyCommunityLinkView,
    MyCommunityView,
)
from momcare_platform.modules.pregnancy.community.api.hospital_views import (
    CommunityReferralAcknowledgeView,
    CommunityReferralDetailView,
    CommunityReferralListView,
    CommunityReferralOutcomeView,
)
from momcare_platform.modules.pregnancy.community.api.portal_views import (
    ChecklistActionView,
    ChecklistDetailView,
    ChecklistListView,
    CommunityMemberAssignView,
    CommunityMemberConsentView,
    CommunityMemberDetailView,
    CommunityMemberListView,
    HomeVisitDetailView,
    HomeVisitListView,
    NgoReferralCancelView,
    NgoReferralDetailView,
    NgoReferralListView,
)
from momcare_platform.modules.pregnancy.companion.api.views import (
    FetalMovementGuidanceView,
    LabourGuidanceView,
    MyBirthPlanView,
    MyContractionListCreateView,
    MyFetalMovementListCreateView,
    PregnancyBirthPlanReviewView,
    PregnancyBirthPlanView,
    PregnancyContractionListView,
    PregnancyFetalMovementListView,
)
from momcare_platform.modules.pregnancy.delivery.api.views import (
    BirthRecordView,
    DischargeView,
    MyBirthRecordView,
    PncScheduleView,
)
from momcare_platform.modules.pregnancy.emergencies.api.rota_views import (
    CrewShiftCancelView,
    CrewShiftDetailView,
    CrewShiftListView,
    RotaView,
    TrainingExpiringView,
    TrainingRecordActionView,
    TrainingRecordDetailView,
    TrainingRecordListView,
)
from momcare_platform.modules.pregnancy.emergencies.api.tracking_views import (
    AmbulancePositionsView,
    FieldAmbulancePositionsView,
    FieldAmbulanceView,
    NgoEmergencyTrackView,
    NgoReferralEmergencyView,
)
from momcare_platform.modules.pregnancy.emergencies.api.views import (
    AmbulanceDeactivateView,
    AmbulanceDetailView,
    AmbulanceListView,
    CrewDeactivateView,
    CrewDetailView,
    CrewListView,
    HospitalCoordinationNoteView,
    HospitalEmergencyActionView,
    HospitalEmergencyDetailView,
    HospitalEmergencyListView,
    MyEmergencyView,
    MySosCancelView,
    MySosView,
    NgoCoordinationNoteView,
    NgoEmergencyActionView,
    NgoEmergencyDetailView,
    NgoEmergencyListView,
)
from momcare_platform.modules.pregnancy.family.api.views import (
    FamilyInvitationAcceptView,
    FamilyInvitationVerifyView,
    FamilyListView,
    FamilySectionView,
    FamilySummaryView,
    MyFamilyAccessDetailView,
    MyFamilyAccessListCreateView,
    MyFamilyAccessResendView,
    MyFamilyAccessRevokeView,
)
from momcare_platform.modules.pregnancy.guidance.api.views import (
    InstructionDetailView,
    InstructionListCreateView,
    MyInstructionListView,
    MyInstructionReadView,
    MyTipsView,
    MyWeeklyContentView,
)
from momcare_platform.modules.pregnancy.home.views import MyHomeView
from momcare_platform.modules.pregnancy.labs.api.views import (
    LabResultListView,
    LabReviewDetailView,
    LabReviewListCreateView,
    LabReviewRejectView,
    LabReviewVerifyView,
    LabTrendView,
    MyDocumentDetailView,
    MyDocumentFileLinkView,
    MyDocumentListCreateView,
    MyLabResultListView,
    MyLabTrendView,
)
from momcare_platform.modules.pregnancy.mental_health.api.views import (
    InstrumentDetailView,
    InstrumentListView,
    MyScreeningListCreateView,
    PregnancyScreeningListCreateView,
    ScreeningDetailView,
    ScreeningFollowUpView,
)
from momcare_platform.modules.pregnancy.messaging.api.views import InboxView as CareMessageInboxView
from momcare_platform.modules.pregnancy.messaging.api.views import (
    MyMessagesReadView,
    MyMessagesView,
    PatientMessagesHandledView,
    PatientMessagesView,
)
from momcare_platform.modules.pregnancy.nutrition.api.views import (
    MyEntryDetailView,
    MyEntryListCreateView,
    MyFoodDetailView,
    MyFoodSearchView,
    MyPhotoAnalyseView,
    MyPhotoConfirmView,
    MyPhotoDetailView,
    MyPhotoDiscardView,
    MyPhotoEstimateView,
    MyPhotoFileLinkView,
    MyPhotoUploadView,
    MyScoreHistoryView,
    MyScoreView,
    MyWaterDaysView,
    MyWaterDetailView,
    MyWaterListCreateView,
    NutritionLogView,
    NutritionRequirementsView,
    NutritionScoreView,
)
from momcare_platform.modules.pregnancy.outreach.api.survey_views import (
    MySurveyListView,
    MySurveyResponseView,
    SurveyActionView,
    SurveyDetailView,
    SurveyListView,
    SurveyResultsView,
)
from momcare_platform.modules.pregnancy.outreach.api.views import (
    BeneficiaryDetailView,
    BeneficiaryExitView,
    BeneficiaryListView,
    CampActionView,
    CampDetailView,
    CampListView,
    ImpactReportExportView,
    ImpactReportView,
    NearbyCampListView,
    ProgrammeCloseView,
    ProgrammeDetailView,
    ProgrammeListView,
    ReportExportView,
    ReportView,
)
from momcare_platform.modules.pregnancy.plus.views import MyPlanView
from momcare_platform.modules.pregnancy.privacy.api.views import (
    AccountClosureCompleteView,
    AccountClosureDetailView,
    AccountClosureListView,
    AccountClosureRejectView,
    ConsoleAccountClosureCompleteView,
    ConsoleAccountClosureDetailView,
    ConsoleAccountClosureListView,
    ConsoleAccountClosureRejectView,
    MyAccountClosureView,
    MyDataExportView,
)
from momcare_platform.modules.pregnancy.reminders.api.views import (
    PregnancyReminderListView,
    ReminderActionView,
    ReminderTaskView,
)
from momcare_platform.modules.pregnancy.reports.api.printout_views import (
    MyPrintoutDetailView,
    MyPrintoutListCreateView,
    PregnancyPrintoutCreateView,
    PrintoutDetailView,
)
from momcare_platform.modules.pregnancy.reports.api.views import (
    AlertResponseView,
    AncIndicatorsView,
    ExecutiveReportView,
    ExportDetailView,
    ExportListCreateView,
    PopulationInsightView,
)
from momcare_platform.modules.pregnancy.supplies.api.views import (
    LowStockView,
    SupplyDetailView,
    SupplyListView,
    SupplyMovementListView,
    SupplyRetireView,
)
from momcare_platform.modules.pregnancy.symptoms.api.views import (
    DangerSignCatalogueView,
    MySymptomDetailView,
    MySymptomListCreateView,
    SymptomReportDetailView,
    SymptomReportListView,
)
from momcare_platform.modules.pregnancy.transfers.api.views import (
    IncomingTransferListView,
    MyHospitalView,
    OutgoingTransferListView,
    TransferAcceptView,
    TransferCancelView,
    TransferDeclineView,
    TransferDetailView,
    TransferListCreateView,
    TransferredPatientDetailView,
    TransferredPatientListView,
    TransferredPatientReadingsView,
)
from momcare_platform.modules.pregnancy.visits.api.views import (
    AncScheduleView,
    MyAncScheduleView,
    MyVisitListView,
    PregnancyVisitListCreateView,
    VisitDetailView,
    WeightGainView,
)
from momcare_platform.modules.pregnancy.vitals.api.bound_views import (
    DataBoundHistoryView,
    EffectiveBoundsView,
    LocationBoundsUpdateView,
    OrganizationBoundsUpdateView,
    PatientBoundsUpdateView,
    SafetyThresholdsView,
)
from momcare_platform.modules.pregnancy.vitals.api.calibration_views import (
    CalibrationCheckDetailView,
    CalibrationCheckListView,
    CalibrationCheckMatchView,
    CalibrationCheckVoidView,
    CalibrationReportView,
    PlatformCalibrationReportView,
    PlatformDeviceModelValidationListView,
    PlatformDeviceModelValidationRevokeView,
)
from momcare_platform.modules.pregnancy.vitals.api.device_views import (
    DeviceCoverageView,
    DeviceDetailView,
    DeviceModelCatalogueView,
    DeviceStatusView,
    MyDevicePairView,
    MyDeviceStatusView,
    MyDeviceUnpairView,
    MyDeviceView,
    MyDeviceWindowsView,
    PlatformDeviceModelDetailView,
    PlatformDeviceModelListView,
)
from momcare_platform.modules.pregnancy.vitals.api.patient_views import (
    MyLatestReadingView,
    MyReadingsView,
    MyRiskView,
    MyVitalsSummaryView,
)
from momcare_platform.modules.pregnancy.vitals.api.views import (
    DeviceAssignView,
    DeviceListCreateView,
    EscalateRiskView,
    LatestReadingsView,
    ReadingListCreateView,
    ReviewRiskView,
    RiskAssessmentView,
    RiskBulkReviewView,
    VitalsSummaryView,
)

router = DefaultRouter() if settings.DEBUG else SimpleRouter()
# Make the trailing slash optional on every router-generated URL so the API
# responds identically to "/patients" and "/patients/".
router.trailing_slash = "/?"

# Core, always-on routes — register each ViewSet here once its app's
# api/views.py is actually implemented (currently stubs — see docs/design/).
# router.register("users", UserViewSet)
# router.register("patients", PatientViewSet)
# router.register("locations", LocationViewSet)
# router.register("staff", StaffViewSet)

# Program routes come from the registry — core never imports a module directly.
# Routes are mounted for every registered program; runtime activation is enforced
# per-request by the module gate (an inactive module returns 503), so URL loading
# never needs a database connection (safe during migrate / check / startup).
for spec in iter_programs():
    router.registry.extend(spec.router_factory().registry)  # type: ignore


app_name = "api"

# Explicit (non-viewset) endpoints — auth, roles, languages — get added here
# once core/users/api/auth.py is implemented, e.g.:
#
# auth_urlpatterns = [
#     re_path(r"^auth/login/?$", LoginView.as_view(), name="auth-login"),
#     re_path(r"^auth/refresh/?$", RefreshTokenView.as_view(), name="auth-refresh"),
#     re_path(r"^auth/logout/?$", LogoutView.as_view(), name="auth-logout"),
#     re_path(r"^auth/me/?$", MeView.as_view(), name="auth-me"),
# ]
# core_urlpatterns = [
#     re_path(r"^organization/?$", OrganizationView.as_view(), name="organization"),
# ]

auth_urlpatterns = [
    re_path(r"^auth/login/?$", LoginView.as_view(), name="auth-login"),
    re_path(r"^auth/refresh/?$", RefreshView.as_view(), name="auth-refresh"),
    re_path(r"^auth/logout/?$", LogoutView.as_view(), name="auth-logout"),
    re_path(r"^auth/me/?$", MeView.as_view(), name="auth-me"),
    # Sign-in sessions (Phase 4): one per refresh-token family, always the
    # caller's own. revoke-all before the id route so it is not read as an id.
    # Phase 9: two-factor sign-in (TOTP) for platform admins.
    re_path(r"^auth/mfa/?$", MFAStatusView.as_view(), name="auth-mfa-status"),
    re_path(r"^auth/mfa/setup/?$", MFASetupView.as_view(), name="auth-mfa-setup"),
    re_path(r"^auth/mfa/confirm/?$", MFAConfirmView.as_view(), name="auth-mfa-confirm"),
    re_path(r"^auth/mfa/recovery-codes/?$", MFARecoveryCodesView.as_view(), name="auth-mfa-recovery-codes"),
    re_path(r"^auth/mfa/disable/?$", MFADisableView.as_view(), name="auth-mfa-disable"),
    re_path(r"^auth/mfa/verify/?$", MFAVerifyView.as_view(), name="auth-mfa-verify"),
    re_path(r"^auth/sessions/?$", MySessionListView.as_view(), name="auth-sessions"),
    re_path(r"^auth/sessions/revoke-all/?$", MySessionRevokeAllView.as_view(), name="auth-sessions-revoke-all"),
    re_path(
        r"^auth/sessions/(?P<auth_session_id>[0-9a-f-]{36})/revoke/?$",
        MySessionRevokeView.as_view(),
        name="auth-session-revoke",
    ),
    # Passwords. Sensitive enough to be throttled harder than the rest.
    re_path(r"^auth/password/change/?$", PasswordChangeView.as_view(), name="password-change"),
    # Names match Neuro_RPM's own auth endpoints exactly (forgot-password ->
    # verify-reset-token -> reset-password), not an arbitrary MomCare scheme.
    re_path(r"^auth/forgot-password/?$", ForgotPasswordView.as_view(), name="auth-forgot-password"),
    re_path(
        r"^auth/verify-reset-token/?$",
        VerifyResetTokenView.as_view(),
        name="auth-verify-reset-token",
    ),
    re_path(r"^auth/reset-password/?$", ResetPasswordView.as_view(), name="auth-reset-password"),
    # A woman signing herself up from the mobile app. Creates a login with no
    # hospital attached — the Patient record only exists once a hospital
    # approves her join request.
    re_path(
        r"^auth/patient/register/?$",
        PatientRegisterView.as_view(),
        name="patient-register",
    ),
    re_path(
        r"^auth/patient/verify-email/?$",
        VerifyPatientEmailView.as_view(),
        name="patient-verify-email",
    ),
    re_path(
        r"^auth/patient/resend-verification/?$",
        ResendPatientVerificationView.as_view(),
        name="patient-resend-verification",
    ),
]

core_urlpatterns = [
    # Reference data for every client, before and after sign-in (Phase 1).
    re_path(r"^meta/validation-rules/?$", ValidationRulesView.as_view(), name="meta-validation-rules"),
    # What the patient app reads on launch: versions, feature switches (Phase 4).
    re_path(r"^app/config/?$", AppConfigView.as_view(), name="app-config"),
    re_path(r"^meta/countries/?$", CountryListView.as_view(), name="meta-countries"),
    re_path(r"^meta/admin-areas/?$", AdminAreaListView.as_view(), name="meta-admin-areas"),
    # The guideline safety net's platform table, with sources (Phase 3, P5).
    re_path(r"^meta/safety-thresholds/?$", SafetyThresholdsView.as_view(), name="meta-safety-thresholds"),
    # Onboarding a hospital creates the tenant itself, not a session — a
    # different kind of action from everything in auth_urlpatterns above,
    # which all assume an organization already exists. Lives here, not under
    # /auth/, so the route name matches the domain concept everywhere else
    # calls this: organization onboarding.
    re_path(r"^organization/onboard/?$", RegisterView.as_view(), name="organization-onboard"),
    re_path(r"^organization/me/?$", MyOrganizationView.as_view(), name="organization-me"),
    re_path(
        r"^organization/me/confidence-threshold/?$",
        OrganizationConfidenceThresholdView.as_view(),
        name="organization-confidence-threshold",
    ),
    re_path(
        r"^organization/me/deactivation-request/?$",
        OrganizationDeactivationRequestView.as_view(),
        name="organization-deactivation-request",
    ),
    re_path(
        r"^organization/me/audit-log/?$",
        OrganizationAuditLogView.as_view(),
        name="organization-audit-log",
    ),
    # Phase 9: the hospital's licence scan (private; signed links only).
    re_path(
        r"^organization/me/license-image/?$",
        OrganizationLicenseImageView.as_view(),
        name="organization-license-image",
    ),
    # The bell icon (Phase 7: per person). /notifications/ is the feed; the two
    # organization/me/notifications routes are the pre-Phase-7 paths the live
    # portal calls, kept as aliases of the same views.
    re_path(r"^notifications/?$", NotificationListView.as_view(), name="notification-list"),
    re_path(
        r"^notifications/unread-count/?$", NotificationUnreadCountView.as_view(), name="notification-unread-count"
    ),
    re_path(
        r"^notifications/mark-all-read/?$", NotificationMarkAllReadView.as_view(), name="notification-mark-all-read"
    ),
    re_path(r"^notifications/preferences/?$", NotificationPreferenceView.as_view(), name="notification-preferences"),
    re_path(
        r"^notifications/(?P<notification_id>[0-9a-f-]{36})/mark-read/?$",
        NotificationMarkReadView.as_view(),
        name="notification-mark-read",
    ),
    re_path(
        r"^organization/me/notifications/?$",
        NotificationListView.as_view(),
        name="organization-notifications",
    ),
    re_path(
        r"^organization/me/notifications/(?P<notification_id>[0-9a-f-]{36})/mark-read/?$",
        NotificationMarkReadView.as_view(),
        name="organization-notification-mark-read",
    ),
    # Locations — a hospital managing its own sites. Immediate-effect,
    # hospital_admin-gated actions; no platform-admin approval anywhere here.
    re_path(r"^locations/?$", LocationListCreateView.as_view(), name="location-list"),
    re_path(
        r"^locations/(?P<location_id>[0-9a-f-]{36})/?$",
        LocationDetailView.as_view(),
        name="location-detail",
    ),
    re_path(
        r"^locations/(?P<location_id>[0-9a-f-]{36})/assignment-status/?$",
        LocationAssignmentStatusView.as_view(),
        name="location-assignment-status",
    ),
    re_path(
        r"^locations/(?P<location_id>[0-9a-f-]{36})/deactivate/?$",
        LocationDeactivateView.as_view(),
        name="location-deactivate",
    ),
    re_path(
        r"^locations/(?P<location_id>[0-9a-f-]{36})/reactivate/?$",
        LocationReactivateView.as_view(),
        name="location-reactivate",
    ),
    re_path(
        r"^locations/(?P<location_id>[0-9a-f-]{36})/move-patients/?$",
        LocationMovePatientsView.as_view(),
        name="location-move-patients",
    ),
    re_path(
        r"^locations/(?P<location_id>[0-9a-f-]{36})/patients/?$",
        LocationPatientsView.as_view(),
        name="location-patients",
    ),
    # Secondary providers — external clinicians referenced on a patient's
    # record. Not platform staff: no login, no role. Their own resource
    # because one such clinician is shared across many patients.
    re_path(
        r"^secondary-providers/?$",
        SecondaryProviderListCreateView.as_view(),
        name="secondary-provider-list",
    ),
    re_path(
        r"^secondary-providers/(?P<provider_id>[0-9a-f-]{36})/?$",
        SecondaryProviderDetailView.as_view(),
        name="secondary-provider-detail",
    ),
    re_path(r"^staff/?$", StaffListView.as_view(), name="staff-list"),
    re_path(
        r"^staff/(?P<staff_id>[0-9a-f-]{36})/?$",
        StaffProfileView.as_view(),
        name="staff-detail",
    ),
    re_path(
        r"^staff/(?P<staff_id>[0-9a-f-]{36})/assignment-status/?$",
        StaffAssignmentStatusView.as_view(),
        name="staff-assignment-status",
    ),
    re_path(
        r"^staff/(?P<staff_id>[0-9a-f-]{36})/audit-report/?$",
        StaffAuditReportView.as_view(),
        name="staff-audit-report",
    ),
    re_path(
        r"^staff/(?P<staff_id>[0-9a-f-]{36})/deactivate/?$",
        StaffDeactivateView.as_view(),
        name="staff-deactivate",
    ),
    re_path(
        r"^staff/(?P<staff_id>[0-9a-f-]{36})/reactivate/?$",
        StaffReactivateView.as_view(),
        name="staff-reactivate",
    ),
    re_path(
        r"^staff/(?P<staff_id>[0-9a-f-]{36})/resend-invite/?$",
        StaffResendInviteView.as_view(),
        name="staff-resend-invite",
    ),
    # Patients — mounted under /api/patients/ so AuditLogMiddleware's PHI
    # prefix already covers every mutation here.
    # Patient self-service — the mobile-app side. She has no organization, so
    # these run on an explicit self-filter rather than tenant scoping; see
    # PatientSelfView's docstring.
    #
    # "my-requests" (hers) and "patient-requests" (the hospital's queue) are
    # deliberately different words, not one nested under the other: two paths
    # that differ by a single segment read the same at a glance, and these are
    # two different people's endpoints with two different permission classes.
    re_path(r"^my-profile/?$", MyProfileView.as_view(), name="my-profile"),
    # Her per-purpose consents (Phase 4, D22) -- before and after enrolment.
    re_path(r"^my-consents/?$", MyConsentListView.as_view(), name="my-consents"),
    re_path(r"^my-consents/(?P<purpose>[a-z_]+)/?$", MyConsentDetailView.as_view(), name="my-consent-detail"),
    # Her notification feed, emergency contacts and alert history (Phase 7).
    re_path(r"^my-notifications/?$", MyNotificationListView.as_view(), name="my-notifications"),
    # 22 Dec 2026: her phone's push registration (app accounts only).
    re_path(r"^my-push-devices/?$", MyPushDevicesView.as_view(), name="my-push-devices"),
    re_path(
        r"^my-notifications/unread-count/?$",
        MyNotificationUnreadCountView.as_view(),
        name="my-notification-unread-count",
    ),
    re_path(
        r"^my-notifications/mark-all-read/?$",
        MyNotificationMarkAllReadView.as_view(),
        name="my-notification-mark-all-read",
    ),
    re_path(
        r"^my-notifications/(?P<notification_id>[0-9a-f-]{36})/mark-read/?$",
        MyNotificationMarkReadView.as_view(),
        name="my-notification-mark-read",
    ),
    re_path(
        r"^my-notifications/(?P<notification_id>[0-9a-f-]{36})/?$",
        MyNotificationDeleteView.as_view(),
        name="my-notification-delete",
    ),
    re_path(r"^my-emergency-contacts/?$", MyEmergencyContactListView.as_view(), name="my-emergency-contacts"),
    re_path(
        r"^my-emergency-contacts/(?P<contact_id>[0-9a-f-]{36})/?$",
        MyEmergencyContactDetailView.as_view(),
        name="my-emergency-contact-detail",
    ),
    re_path(r"^my-alerts/?$", MyAlertListView.as_view(), name="my-alerts"),
    # The family "I am with her" link from a High alert email: no sign-in.
    re_path(r"^public/acknowledge-presence/?$", AcknowledgePresenceView.as_view(), name="acknowledge-presence"),
    re_path(r"^hospitals/?$", HospitalDirectoryView.as_view(), name="hospital-directory"),
    re_path(
        r"^my-requests/?$",
        PatientJoinRequestView.as_view(),
        name="my-requests",
    ),
    re_path(
        r"^my-requests/(?P<request_id>[0-9a-f-]{36})/withdraw/?$",
        JoinRequestWithdrawView.as_view(),
        name="my-request-withdraw",
    ),
    # The hospital's side: requests sent to it by patients.
    re_path(r"^patient-requests/?$", JoinRequestReviewView.as_view(), name="patient-request-list"),
    re_path(
        r"^patient-requests/(?P<request_id>[0-9a-f-]{36})/?$",
        JoinRequestDetailView.as_view(),
        name="patient-request-detail",
    ),
    # No approve route: the hospital opens the request in the normal onboarding
    # form and saves it (POST /patients/ with join_request) -- that save IS the
    # approval.
    re_path(
        r"^patient-requests/(?P<request_id>[0-9a-f-]{36})/reject/?$",
        JoinRequestRejectView.as_view(),
        name="patient-request-reject",
    ),
    re_path(r"^patients/?$", PatientListCreateView.as_view(), name="patient-list"),
    re_path(r"^patients/worklist/?$", PatientWorklistView.as_view(), name="patient-worklist"),
    re_path(
        r"^patients/dashboard-kpis/?$",
        PatientDashboardKpisView.as_view(),
        name="patient-dashboard-kpis",
    ),
    re_path(
        r"^patients/quick-lookup-kpis/?$",
        PatientQuickLookupKpisView.as_view(),
        name="patient-quick-lookup-kpis",
    ),
    re_path(
        r"^patients/(?P<patient_id>[0-9a-f-]{36})/?$",
        PatientDetailView.as_view(),
        name="patient-detail",
    ),
    re_path(
        r"^patients/(?P<patient_id>[0-9a-f-]{36})/emergency-contacts/?$",
        PatientEmergencyContactListView.as_view(),
        name="patient-emergency-contacts",
    ),
    re_path(
        r"^patients/(?P<patient_id>[0-9a-f-]{36})/emergency-contacts/(?P<contact_id>[0-9a-f-]{36})/?$",
        PatientEmergencyContactDetailView.as_view(),
        name="patient-emergency-contact-detail",
    ),
    re_path(
        r"^patients/(?P<patient_id>[0-9a-f-]{36})/consents/?$",
        PatientConsentListView.as_view(),
        name="patient-consents",
    ),
    re_path(
        r"^patients/(?P<patient_id>[0-9a-f-]{36})/consents/history/?$",
        PatientConsentHistoryView.as_view(),
        name="patient-consent-history",
    ),
    re_path(
        r"^patients/(?P<patient_id>[0-9a-f-]{36})/ai-summary/?$",
        PatientAISummaryView.as_view(),
        name="patient-ai-summary",
    ),
    # Deactivate, never delete — the same soft-deactivation Locations and
    # Staff already use.
    re_path(
        r"^patients/(?P<patient_id>[0-9a-f-]{36})/deactivate/?$",
        PatientDeactivateView.as_view(),
        name="patient-deactivate",
    ),
    re_path(
        r"^patients/(?P<patient_id>[0-9a-f-]{36})/reactivate/?$",
        PatientReactivateView.as_view(),
        name="patient-reactivate",
    ),
    re_path(
        r"^patients/(?P<patient_id>[0-9a-f-]{36})/pregnancies/?$",
        PregnancyListCreateView.as_view(),
        name="pregnancy-list",
    ),
    re_path(
        r"^patients/(?P<patient_id>[0-9a-f-]{36})/pregnancies/(?P<pregnancy_id>[0-9a-f-]{36})/?$",
        PregnancyDetailView.as_view(),
        name="pregnancy-detail",
    ),
    # Care team is three direct columns on Pregnancy (provider/nurse/
    # care_manager), read and written through the pregnancy endpoints above —
    # there is no separate care-team endpoint any more.
    # Monitoring — readings hang off a pregnancy, never a patient, because a
    # reading only means something in the context of gestational age.
    re_path(
        r"^pregnancies/(?P<pregnancy_id>[0-9a-f-]{36})/readings/?$",
        ReadingListCreateView.as_view(),
        name="reading-list",
    ),
    re_path(
        r"^pregnancies/(?P<pregnancy_id>[0-9a-f-]{36})/readings/latest/?$",
        LatestReadingsView.as_view(),
        name="reading-latest",
    ),
    re_path(
        r"^pregnancies/(?P<pregnancy_id>[0-9a-f-]{36})/vitals-summary/?$",
        VitalsSummaryView.as_view(),
        name="vitals-summary",
    ),
    # The patient's own, read-only side of vitals. Readings are recorded by the hospital or a
    # device, never by her; the staff routes above stay staff-only.
    re_path(
        r"^pregnancies/(?P<pregnancy_id>[0-9a-f-]{36})/my-readings/?$",
        MyReadingsView.as_view(),
        name="my-readings",
    ),
    re_path(
        r"^pregnancies/(?P<pregnancy_id>[0-9a-f-]{36})/my-readings/latest/?$",
        MyLatestReadingView.as_view(),
        name="my-readings-latest",
    ),
    re_path(
        r"^pregnancies/(?P<pregnancy_id>[0-9a-f-]{36})/my-vitals-summary/?$",
        MyVitalsSummaryView.as_view(),
        name="my-vitals-summary",
    ),
    re_path(
        r"^pregnancies/(?P<pregnancy_id>[0-9a-f-]{36})/my-risk/?$",
        MyRiskView.as_view(),
        name="my-risk",
    ),
    re_path(
        r"^pregnancies/(?P<pregnancy_id>[0-9a-f-]{36})/device/?$",
        DeviceAssignView.as_view(),
        name="pregnancy-device",
    ),
    re_path(r"^devices/?$", DeviceListCreateView.as_view(), name="device-list"),
    # Phase 5: one band, its status and its data coverage (hospital staff).
    re_path(r"^devices/(?P<device_id>[0-9a-f-]{36})/?$", DeviceDetailView.as_view(), name="device-detail"),
    re_path(r"^devices/(?P<device_id>[0-9a-f-]{36})/status/?$", DeviceStatusView.as_view(), name="device-status"),
    re_path(
        r"^devices/(?P<device_id>[0-9a-f-]{36})/coverage/?$",
        DeviceCoverageView.as_view(),
        name="device-coverage",
    ),
    re_path(r"^device-models/?$", DeviceModelCatalogueView.as_view(), name="device-model-catalogue"),
    # Phase 15: cuff calibration checks of the band (clinicians record).
    re_path(r"^device-calibration-checks/?$", CalibrationCheckListView.as_view(), name="device-calibration-checks"),
    re_path(
        r"^device-calibration-checks/report/?$",
        CalibrationReportView.as_view(),
        name="device-calibration-report",
    ),
    re_path(
        r"^device-calibration-checks/(?P<check_id>[0-9a-f-]{36})/?$",
        CalibrationCheckDetailView.as_view(),
        name="device-calibration-check-detail",
    ),
    re_path(
        r"^device-calibration-checks/(?P<check_id>[0-9a-f-]{36})/match/?$",
        CalibrationCheckMatchView.as_view(),
        name="device-calibration-check-match",
    ),
    re_path(
        r"^device-calibration-checks/(?P<check_id>[0-9a-f-]{36})/void/?$",
        CalibrationCheckVoidView.as_view(),
        name="device-calibration-check-void",
    ),
    # Her band (patient app). No ids in these URLs: everything resolves
    # through her own active pregnancy, so there is nothing to probe with.
    re_path(r"^my-device/?$", MyDeviceView.as_view(), name="my-device"),
    re_path(r"^my-device/pair/?$", MyDevicePairView.as_view(), name="my-device-pair"),
    re_path(r"^my-device/unpair/?$", MyDeviceUnpairView.as_view(), name="my-device-unpair"),
    re_path(r"^my-device/status/?$", MyDeviceStatusView.as_view(), name="my-device-status"),
    re_path(r"^my-device/windows/?$", MyDeviceWindowsView.as_view(), name="my-device-windows"),
    # Risk — assessments record transitions, not every reading.
    re_path(
        r"^pregnancies/(?P<pregnancy_id>[0-9a-f-]{36})/risk/?$",
        RiskAssessmentView.as_view(),
        name="risk-assessments",
    ),
    re_path(
        r"^pregnancies/(?P<pregnancy_id>[0-9a-f-]{36})/risk/(?P<assessment_id>[0-9a-f-]{36})/review/?$",
        ReviewRiskView.as_view(),
        name="risk-review",
    ),
    re_path(
        r"^pregnancies/(?P<pregnancy_id>[0-9a-f-]{36})/risk/(?P<assessment_id>[0-9a-f-]{36})/escalate/?$",
        EscalateRiskView.as_view(),
        name="risk-escalate",
    ),
    # Risk Review/Low Confidence/Monitoring Follow-up/Unseen Readings/Reading
    # Reminder used to each be their own standing endpoint here -- collapsed
    # into `?workflow=`/`?care_activity=` query params on GET /api/patients/
    # instead, matching Neuro_RPM's own one-endpoint convention. See
    # PatientListCreateView._apply_workflow_and_care_activity and CLAUDE.md's
    # "Care Activities" section for the history. review/escalate/bulk-review
    # are unaffected -- those are POST actions in Neuro_RPM too, not query
    # params, so only the GET/listing side was ever in scope for this move.
    re_path(r"^risk/bulk-review/?$", RiskBulkReviewView.as_view(), name="risk-bulk-review"),
    # Data bounds (Phase 3, D6): custom normal ranges per hospital / location /
    # patient over the platform guideline table, plus their append-only history.
    re_path(r"^data-bounds/?$", EffectiveBoundsView.as_view(), name="data-bounds"),
    re_path(r"^data-bounds/history/?$", DataBoundHistoryView.as_view(), name="data-bound-history"),
    re_path(
        r"^data-bounds/organization/?$",
        OrganizationBoundsUpdateView.as_view(),
        name="data-bounds-organization",
    ),
    re_path(
        r"^data-bounds/locations/(?P<location_id>[0-9a-f-]{36})/?$",
        LocationBoundsUpdateView.as_view(),
        name="data-bounds-location",
    ),
    re_path(
        r"^data-bounds/patients/(?P<patient_id>[0-9a-f-]{36})/?$",
        PatientBoundsUpdateView.as_view(),
        name="data-bounds-patient",
    ),
    # Clinical contact logging -- hangs off a patient, not a pregnancy (see
    # core/monitoring/models.py's own docstring for why): a patient can
    # exist with no pregnancy yet, and a note logged between two pregnancies
    # has nowhere else to point.
    re_path(
        r"^patients/(?P<patient_id>[0-9a-f-]{36})/monitoring/?$",
        PatientMonitoringView.as_view(),
        name="patient-monitoring",
    ),
    re_path(
        r"^patients/(?P<patient_id>[0-9a-f-]{36})/monitoring/sessions/?$",
        PatientMonitoringSessionsView.as_view(),
        name="patient-monitoring-sessions",
    ),
    re_path(
        r"^patients/(?P<patient_id>[0-9a-f-]{36})/monitoring/notes/?$",
        PatientMonitoringNotesView.as_view(),
        name="patient-monitoring-notes",
    ),
    # Flat by id -- same reasoning as /alerts/<id>/ being flat even though
    # an Alert hangs off a Pregnancy.
    re_path(
        r"^monitoring-sessions/(?P<session_id>[0-9a-f-]{36})/?$",
        MonitoringSessionDetailView.as_view(),
        name="monitoring-session-detail",
    ),
    re_path(
        r"^monitoring-notes/(?P<note_id>[0-9a-f-]{36})/?$",
        MonitoringNoteDetailView.as_view(),
        name="monitoring-note-detail",
    ),
    re_path(
        r"^monitoring-notes/enhance/?$",
        MonitoringNoteEnhanceView.as_view(),
        name="monitoring-note-enhance",
    ),
    # The tag catalogue notes draw from -- org-level (hospital-wide) or
    # location-level, see ClinicalTag's own docstring.
    re_path(r"^clinical-tags/?$", ClinicalTagListCreateView.as_view(), name="clinical-tag-list"),
    re_path(
        r"^clinical-tags/(?P<tag_id>[0-9a-f-]{36})/?$",
        ClinicalTagDetailView.as_view(),
        name="clinical-tag-detail",
    ),
    # Reusable canned note text -- org-level (hospital-wide) or
    # location-level, see NoteTemplate's own docstring. Purely a content
    # library, no linkage to MonitoringNote (the frontend copies `content`
    # into a new note's text field, matching Neuro_RPM's own real design).
    re_path(r"^note-templates/?$", NoteTemplateListCreateView.as_view(), name="note-template-list"),
    re_path(
        r"^note-templates/(?P<template_id>[0-9a-f-]{36})/?$",
        NoteTemplateDetailView.as_view(),
        name="note-template-detail",
    ),
    # The status-label catalogue -- org-level (hospital-wide) or
    # location-level, see StatusLabel's own docstring. Decoupled from
    # PatientStatus below (a picker source, not a foreign key).
    re_path(r"^status-labels/?$", StatusLabelListCreateView.as_view(), name="status-label-list"),
    re_path(
        r"^status-labels/(?P<label_id>[0-9a-f-]{36})/?$",
        StatusLabelDetailView.as_view(),
        name="status-label-detail",
    ),
    # A patient's status timeline -- nested under the patient, same shape as
    # monitoring notes above.
    re_path(
        r"^patients/(?P<patient_id>[0-9a-f-]{36})/statuses/?$",
        PatientStatusListCreateView.as_view(),
        name="patient-status-list",
    ),
    re_path(
        r"^patient-statuses/(?P<status_id>[0-9a-f-]{36})/?$",
        PatientStatusDetailView.as_view(),
        name="patient-status-detail",
    ),
    # The queue a clinician works from.
    # Aggregates for the portal overview.
    # Alerts — the push side of the same information.
    re_path(r"^alerts/?$", AlertListView.as_view(), name="alert-list"),
    re_path(
        r"^alerts/(?P<alert_id>[0-9a-f-]{36})/?$",
        AlertDetailView.as_view(),
        name="alert-detail",
    ),
    re_path(
        r"^alerts/(?P<alert_id>[0-9a-f-]{36})/acknowledge/?$",
        AlertAcknowledgeView.as_view(),
        name="alert-acknowledge",
    ),
    re_path(
        r"^alerts/(?P<alert_id>[0-9a-f-]{36})/resolve/?$",
        AlertResolveView.as_view(),
        name="alert-resolve",
    ),
    # Platform admin console (Phase 9): cross-tenant by design, every view
    # under bypass_rls() and IsPlatformAdmin (core/platform_admin/api/
    # console_views.py). Django admin stays as a fallback; both call the same
    # services (organization/review.py, platform_admin/services.py).
    re_path(r"^platform-admin/overview/?$", OverviewView.as_view(), name="platform-admin-overview"),
    re_path(r"^platform-admin/applications/?$", ApplicationListView.as_view(), name="platform-admin-applications"),
    # Phase 10A: platform-admin/ngos/... lives in ngo_urlpatterns below (NGO applications are their own
    # model) and merges them into applications/ above.
    re_path(r"^platform-admin/hospitals/?$", HospitalListView.as_view(), name="platform-admin-hospitals"),
    re_path(
        r"^platform-admin/hospitals/(?P<organization_id>[0-9a-f-]{36})/?$",
        HospitalDetailView.as_view(),
        name="platform-admin-hospital-detail",
    ),
    re_path(
        r"^platform-admin/hospitals/(?P<organization_id>[0-9a-f-]{36})/license-image/?$",
        HospitalLicenseImageView.as_view(),
        name="platform-admin-hospital-license-image",
    ),
    re_path(
        r"^platform-admin/hospitals/(?P<organization_id>[0-9a-f-]{36})/approve/?$",
        HospitalDecisionView.as_view(decision_action="approve"),
        name="platform-admin-hospital-approve",
    ),
    re_path(
        r"^platform-admin/hospitals/(?P<organization_id>[0-9a-f-]{36})/reject/?$",
        HospitalDecisionView.as_view(decision_action="reject"),
        name="platform-admin-hospital-reject",
    ),
    re_path(
        r"^platform-admin/hospitals/(?P<organization_id>[0-9a-f-]{36})/suspend/?$",
        HospitalDecisionView.as_view(decision_action="suspend"),
        name="platform-admin-hospital-suspend",
    ),
    re_path(
        r"^platform-admin/hospitals/(?P<organization_id>[0-9a-f-]{36})/reactivate/?$",
        HospitalDecisionView.as_view(decision_action="reactivate"),
        name="platform-admin-hospital-reactivate",
    ),
    re_path(
        r"^platform-admin/organizations/?$",
        OrganizationDirectoryView.as_view(),
        name="platform-admin-organizations",
    ),
    re_path(
        r"^platform-admin/organizations/(?P<organization_id>[0-9a-f-]{36})/?$",
        HospitalDetailView.as_view(),
        name="platform-admin-organization-detail",
    ),
    re_path(
        r"^platform-admin/deactivation-requests/?$",
        DeactivationRequestListView.as_view(),
        name="platform-admin-deactivation-requests",
    ),
    re_path(
        r"^platform-admin/deactivation-requests/(?P<request_id>[0-9a-f-]{36})/?$",
        DeactivationRequestDetailView.as_view(),
        name="platform-admin-deactivation-request-detail",
    ),
    re_path(
        r"^platform-admin/deactivation-requests/(?P<request_id>[0-9a-f-]{36})/approve/?$",
        DeactivationRequestDecisionView.as_view(approve=True),
        name="platform-admin-deactivation-request-approve",
    ),
    re_path(
        r"^platform-admin/deactivation-requests/(?P<request_id>[0-9a-f-]{36})/dismiss/?$",
        DeactivationRequestDecisionView.as_view(approve=False),
        name="platform-admin-deactivation-request-dismiss",
    ),
    re_path(r"^platform-admin/activity/?$", ActivityListView.as_view(), name="platform-admin-activity"),
    re_path(r"^platform-admin/users/?$", AccountListView.as_view(), name="platform-admin-users"),
    re_path(
        r"^platform-admin/users/(?P<user_id>[0-9a-f-]{36})/?$",
        AccountDetailView.as_view(),
        name="platform-admin-user-detail",
    ),
    re_path(
        r"^platform-admin/users/(?P<user_id>[0-9a-f-]{36})/suspend/?$",
        AccountActionView.as_view(decision_action="suspend"),
        name="platform-admin-user-suspend",
    ),
    re_path(
        r"^platform-admin/users/(?P<user_id>[0-9a-f-]{36})/reactivate/?$",
        AccountActionView.as_view(decision_action="reactivate"),
        name="platform-admin-user-reactivate",
    ),
    re_path(
        r"^platform-admin/users/(?P<user_id>[0-9a-f-]{36})/force-password-reset/?$",
        AccountActionView.as_view(decision_action="force-password-reset"),
        name="platform-admin-user-force-password-reset",
    ),
    re_path(
        r"^platform-admin/users/(?P<user_id>[0-9a-f-]{36})/revoke-sessions/?$",
        AccountActionView.as_view(decision_action="revoke-sessions"),
        name="platform-admin-user-revoke-sessions",
    ),
    re_path(r"^platform-admin/system-health/?$", SystemHealthView.as_view(), name="platform-admin-system-health"),
    re_path(r"^platform-admin/settings/?$", PlatformSettingsView.as_view(), name="platform-admin-settings"),
    # Phase 5: the band-model catalogue (MC-005).
    re_path(
        r"^platform-admin/device-models/?$",
        PlatformDeviceModelListView.as_view(),
        name="platform-admin-device-models",
    ),
    re_path(
        r"^platform-admin/device-models/(?P<model_id>[0-9a-f-]{36})/?$",
        PlatformDeviceModelDetailView.as_view(),
        name="platform-admin-device-model-detail",
    ),
    # Phase 15: the calibration evidence and the approved-model list.
    re_path(
        r"^platform-admin/device-models/(?P<model_id>[0-9a-f-]{36})/calibration-report/?$",
        PlatformCalibrationReportView.as_view(),
        name="platform-admin-device-model-calibration-report",
    ),
    re_path(
        r"^platform-admin/device-models/(?P<model_id>[0-9a-f-]{36})/validations/?$",
        PlatformDeviceModelValidationListView.as_view(),
        name="platform-admin-device-model-validations",
    ),
    re_path(
        r"^platform-admin/device-models/(?P<model_id>[0-9a-f-]{36})/validations/"
        r"(?P<validation_id>[0-9a-f-]{36})/revoke/?$",
        PlatformDeviceModelValidationRevokeView.as_view(),
        name="platform-admin-device-model-validation-revoke",
    ),
    re_path(
        r"^platform-admin/ai-config/?$",
        AIProviderConfigView.as_view(),
        name="platform-admin-ai-config",
    ),
    re_path(
        r"^platform-admin/ai-config/available-models/?$",
        AIAvailableModelsView.as_view(),
        name="platform-admin-ai-available-models",
    ),
    re_path(
        r"^platform-admin/ai-config/summary-templates/?$",
        AISummaryTemplateListCreateView.as_view(),
        name="platform-admin-summary-templates",
    ),
    re_path(
        r"^platform-admin/ai-config/summary-templates/(?P<template_id>[0-9a-f-]+)/activate/?$",
        AISummaryTemplateActivateView.as_view(),
        name="platform-admin-summary-template-activate",
    ),
    re_path(
        r"^platform-admin/ai-config/summary-templates/(?P<template_id>[0-9a-f-]+)/deactivate/?$",
        AISummaryTemplateDeactivateView.as_view(),
        name="platform-admin-summary-template-deactivate",
    ),
    re_path(
        r"^platform-admin/ai-config/summary-templates/enhance/?$",
        AISummaryTemplateEnhanceView.as_view(),
        name="platform-admin-summary-template-enhance",
    ),
    # Monthly Care Plan -- docs/design/2026-10-05-care-plan-design.md. Reads are
    # one aggregate response; writes are per section (different permissions).
    re_path(r"^care-plans/?$", CarePlanListView.as_view(), name="care-plan-list"),
    re_path(r"^care-plans/(?P<plan_id>[0-9a-f-]{36})/?$", CarePlanDetailView.as_view(), name="care-plan-detail"),
    re_path(
        r"^pregnancies/(?P<pregnancy_id>[0-9a-f-]{36})/current-care-plan/?$",
        CurrentCarePlanView.as_view(),
        name="current-care-plan",
    ),
    re_path(
        r"^pregnancies/(?P<pregnancy_id>[0-9a-f-]{36})/current-care-plan/nutrition/?$",
        CurrentNutritionView.as_view(),
        name="current-care-plan-nutrition",
    ),
    re_path(
        r"^pregnancies/(?P<pregnancy_id>[0-9a-f-]{36})/current-care-plan/exercise/?$",
        CurrentExerciseView.as_view(),
        name="current-care-plan-exercise",
    ),
    re_path(
        r"^pregnancies/(?P<pregnancy_id>[0-9a-f-]{36})/current-care-plan/medications/?$",
        CurrentMedicationsView.as_view(),
        name="current-care-plan-medications",
    ),
    re_path(
        r"^pregnancies/(?P<pregnancy_id>[0-9a-f-]{36})/current-care-plan/notes/?$",
        CurrentNotesView.as_view(),
        name="current-care-plan-notes",
    ),
    # The patient's own, read-only view of every month's plan -- the staff routes above
    # stay staff-only.
    re_path(r"^my-care-plans/?$", MyCarePlanListView.as_view(), name="my-care-plans"),
    re_path(
        r"^my-care-plans/(?P<plan_id>[0-9a-f-]{36}|[^/]+)/?$",
        MyCarePlanDetailView.as_view(),
        name="my-care-plan-detail",
    ),
    re_path(
        r"^care-plans/(?P<plan_id>[0-9a-f-]{36})/adjustments/?$",
        AdjustmentCreateView.as_view(),
        name="care-plan-adjustment-create",
    ),
    re_path(
        r"^care-plans/(?P<plan_id>[0-9a-f-]{36})/adjustments/(?P<adjustment_id>[0-9a-f-]{36})/?$",
        AdjustmentDetailView.as_view(),
        name="care-plan-adjustment-detail",
    ),
    re_path(
        r"^care-plans/(?P<plan_id>[0-9a-f-]{36})/medications/?$",
        MedicationCreateView.as_view(),
        name="care-plan-medication-create",
    ),
    re_path(
        r"^care-plans/(?P<plan_id>[0-9a-f-]{36})/medications/(?P<medication_id>[0-9a-f-]{36})/?$",
        MedicationDetailView.as_view(),
        name="care-plan-medication-detail",
    ),
    re_path(
        r"^care-plans/(?P<plan_id>[0-9a-f-]{36})/notes/?$",
        NoteCreateView.as_view(),
        name="care-plan-note-create",
    ),
    re_path(
        r"^care-plans/(?P<plan_id>[0-9a-f-]{36})/notes/(?P<note_id>[0-9a-f-]{36})/?$",
        NoteDetailView.as_view(),
        name="care-plan-note-detail",
    ),
    re_path(
        r"^care-plans/(?P<plan_id>[0-9a-f-]{36})/allergies-conditions/?$",
        AllergiesConditionsView.as_view(),
        name="care-plan-allergies-conditions",
    ),
    re_path(r"^care-plans/(?P<plan_id>[0-9a-f-]{36})/review/?$", ReviewView.as_view(), name="care-plan-review"),
    re_path(r"^care-plans/(?P<plan_id>[0-9a-f-]{36})/finalize/?$", FinalizeView.as_view(), name="care-plan-finalize"),
    re_path(r"^care-plans/(?P<plan_id>[0-9a-f-]{36})/reopen/?$", ReopenView.as_view(), name="care-plan-reopen"),
    re_path(r"^care-plan-preferences/?$", PreferenceListView.as_view(), name="care-plan-preference-list"),
    re_path(
        r"^care-plan-preferences/(?P<preference_id>[0-9a-f-]{36})/?$",
        PreferenceDetailView.as_view(),
        name="care-plan-preference-detail",
    ),
    re_path(
        r"^care-plan-preferences/(?P<preference_id>[0-9a-f-]{36})/approve/?$",
        PreferenceApproveView.as_view(),
        name="care-plan-preference-approve",
    ),
    re_path(
        r"^care-plan-preferences/(?P<preference_id>[0-9a-f-]{36})/reject/?$",
        PreferenceRejectView.as_view(),
        name="care-plan-preference-reject",
    ),
    re_path(
        r"^care-plan-preferences/(?P<preference_id>[0-9a-f-]{36})/deactivate/?$",
        PreferenceDeactivateView.as_view(),
        name="care-plan-preference-deactivate",
    ),
]

# Phase 6: documents, OCR extraction jobs, lab reviews and lab results.
_UUID = r"(?P<{}>[0-9a-f-]{{36}})"
document_urlpatterns = [
    re_path(r"^documents/?$", DocumentListCreateView.as_view(), name="documents"),
    re_path(rf"^documents/{_UUID.format('asset_id')}/?$", DocumentDetailView.as_view(), name="document-detail"),
    re_path(
        rf"^documents/{_UUID.format('asset_id')}/file-link/?$",
        DocumentFileLinkView.as_view(),
        name="document-file-link",
    ),
    re_path(r"^document-extractions/?$", ExtractionCreateView.as_view(), name="document-extractions"),
    re_path(
        rf"^document-extractions/{_UUID.format('extraction_id')}/?$",
        ExtractionDetailView.as_view(),
        name="document-extraction-detail",
    ),
    re_path(r"^lab-reviews/?$", LabReviewListCreateView.as_view(), name="lab-reviews"),
    re_path(rf"^lab-reviews/{_UUID.format('review_id')}/?$", LabReviewDetailView.as_view(), name="lab-review-detail"),
    re_path(
        rf"^lab-reviews/{_UUID.format('review_id')}/verify/?$",
        LabReviewVerifyView.as_view(),
        name="lab-review-verify",
    ),
    re_path(
        rf"^lab-reviews/{_UUID.format('review_id')}/reject/?$",
        LabReviewRejectView.as_view(),
        name="lab-review-reject",
    ),
    re_path(r"^lab-results/?$", LabResultListView.as_view(), name="lab-results"),
    re_path(r"^lab-results/trend/?$", LabTrendView.as_view(), name="lab-results-trend"),
    # Hers (mobile).
    re_path(r"^my-documents/?$", MyDocumentListCreateView.as_view(), name="my-documents"),
    re_path(
        rf"^my-documents/{_UUID.format('asset_id')}/?$", MyDocumentDetailView.as_view(), name="my-document-detail"
    ),
    re_path(
        rf"^my-documents/{_UUID.format('asset_id')}/file-link/?$",
        MyDocumentFileLinkView.as_view(),
        name="my-document-file-link",
    ),
    re_path(r"^my-profile/extractions/?$", MyProfileExtractionCreateView.as_view(), name="my-profile-extractions"),
    re_path(
        rf"^my-profile/extractions/{_UUID.format('extraction_id')}/?$",
        MyProfileExtractionDetailView.as_view(),
        name="my-profile-extraction-detail",
    ),
    re_path(r"^my-lab-results/?$", MyLabResultListView.as_view(), name="my-lab-results"),
    re_path(r"^my-lab-results/trend/?$", MyLabTrendView.as_view(), name="my-lab-results-trend"),
]

# Phase 8: clinical workflows.
clinical_workflow_urlpatterns = [
    # Symptom / danger-sign reports (MC-026).
    re_path(r"^meta/danger-signs/?$", DangerSignCatalogueView.as_view(), name="meta-danger-signs"),
    re_path(r"^symptom-reports/?$", SymptomReportListView.as_view(), name="symptom-reports"),
    re_path(
        rf"^symptom-reports/{_UUID.format('report_id')}/?$",
        SymptomReportDetailView.as_view(),
        name="symptom-report-detail",
    ),
    re_path(r"^my-symptoms/?$", MySymptomListCreateView.as_view(), name="my-symptoms"),
    re_path(rf"^my-symptoms/{_UUID.format('report_id')}/?$", MySymptomDetailView.as_view(), name="my-symptom-detail"),
    # Medicine adherence and exercise (MC-025/027/028).
    re_path(
        rf"^care-plans/{_UUID.format('plan_id')}/medications/{_UUID.format('medication_id')}/schedule/?$",
        MedicationScheduleView.as_view(),
        name="care-plan-medication-schedule",
    ),
    re_path(
        rf"^pregnancies/{_UUID.format('pregnancy_id')}/medication-adherence/?$",
        ComplianceTimelineView.as_view(),
        name="medication-adherence",
    ),
    re_path(
        rf"^pregnancies/{_UUID.format('pregnancy_id')}/exercise-logs/?$",
        ExerciseLogListView.as_view(),
        name="exercise-logs",
    ),
    re_path(r"^my-medicines/doses/?$", MyDoseListView.as_view(), name="my-medicine-doses"),
    re_path(r"^my-medicines/schedules/?$", MyScheduleListView.as_view(), name="my-medicine-schedules"),
    re_path(
        rf"^my-medicines/doses/{_UUID.format('dose_id')}/confirm/?$",
        MyDoseConfirmView.as_view(),
        name="my-medicine-dose-confirm",
    ),
    re_path(r"^my-exercise/?$", MyExerciseView.as_view(), name="my-exercise"),
    re_path(r"^my-exercise/log/?$", MyExerciseLogView.as_view(), name="my-exercise-log"),
    # Phase 14: her daily food log, food search, meal photos, Nutrition Score.
    re_path(
        r"^meta/nutrition-requirements/?$", NutritionRequirementsView.as_view(), name="meta-nutrition-requirements"
    ),
    re_path(r"^my-nutrition/foods/?$", MyFoodSearchView.as_view(), name="my-nutrition-foods"),
    re_path(
        r"^my-nutrition/foods/(?P<provider>[a-z_]{1,10})/(?P<food_id>[A-Za-z0-9_.-]{1,64})/?$",
        MyFoodDetailView.as_view(),
        name="my-nutrition-food-detail",
    ),
    re_path(r"^my-nutrition/entries/?$", MyEntryListCreateView.as_view(), name="my-nutrition-entries"),
    re_path(
        rf"^my-nutrition/entries/{_UUID.format('entry_id')}/?$",
        MyEntryDetailView.as_view(),
        name="my-nutrition-entry-detail",
    ),
    re_path(r"^my-nutrition/water/?$", MyWaterListCreateView.as_view(), name="my-nutrition-water"),
    re_path(r"^my-nutrition/water/days/?$", MyWaterDaysView.as_view(), name="my-nutrition-water-days"),
    re_path(
        rf"^my-nutrition/water/{_UUID.format('drink_id')}/?$",
        MyWaterDetailView.as_view(),
        name="my-nutrition-water-detail",
    ),
    re_path(r"^my-nutrition/score/?$", MyScoreView.as_view(), name="my-nutrition-score"),
    re_path(r"^my-nutrition/scores/?$", MyScoreHistoryView.as_view(), name="my-nutrition-scores"),
    re_path(r"^my-nutrition/photos/?$", MyPhotoUploadView.as_view(), name="my-nutrition-photos"),
    re_path(
        rf"^my-nutrition/photos/{_UUID.format('photo_id')}/?$",
        MyPhotoDetailView.as_view(),
        name="my-nutrition-photo-detail",
    ),
    re_path(
        rf"^my-nutrition/photos/{_UUID.format('photo_id')}/analyse/?$",
        MyPhotoAnalyseView.as_view(),
        name="my-nutrition-photo-analyse",
    ),
    re_path(
        rf"^my-nutrition/photos/{_UUID.format('photo_id')}/estimate/?$",
        MyPhotoEstimateView.as_view(),
        name="my-nutrition-photo-estimate",
    ),
    re_path(
        rf"^my-nutrition/photos/{_UUID.format('photo_id')}/confirm/?$",
        MyPhotoConfirmView.as_view(),
        name="my-nutrition-photo-confirm",
    ),
    re_path(
        rf"^my-nutrition/photos/{_UUID.format('photo_id')}/discard/?$",
        MyPhotoDiscardView.as_view(),
        name="my-nutrition-photo-discard",
    ),
    re_path(
        rf"^my-nutrition/photos/{_UUID.format('photo_id')}/file-link/?$",
        MyPhotoFileLinkView.as_view(),
        name="my-nutrition-photo-file-link",
    ),
    re_path(
        rf"^pregnancies/{_UUID.format('pregnancy_id')}/nutrition-log/?$",
        NutritionLogView.as_view(),
        name="nutrition-log",
    ),
    re_path(
        rf"^pregnancies/{_UUID.format('pregnancy_id')}/nutrition-score/?$",
        NutritionScoreView.as_view(),
        name="nutrition-score",
    ),
    # Availability and appointments (MC-029...031, MC-045).
    re_path(r"^availability-slots/?$", AvailabilitySlotListCreateView.as_view(), name="availability-slots"),
    re_path(r"^availability-slots/bulk/?$", AvailabilitySlotBulkCreateView.as_view(), name="availability-slots-bulk"),
    re_path(
        rf"^availability-slots/{_UUID.format('slot_id')}/?$",
        AvailabilitySlotDetailView.as_view(),
        name="availability-slot-detail",
    ),
    re_path(r"^appointments/?$", AppointmentListCreateView.as_view(), name="appointments"),
    re_path(r"^appointments/today/?$", AppointmentTodayView.as_view(), name="appointments-today"),
    re_path(
        rf"^appointments/{_UUID.format('appointment_id')}/?$",
        AppointmentDetailView.as_view(),
        name="appointment-detail",
    ),
    re_path(
        rf"^appointments/{_UUID.format('appointment_id')}/cancel/?$",
        AppointmentCancelView.as_view(),
        name="appointment-cancel",
    ),
    re_path(
        rf"^appointments/{_UUID.format('appointment_id')}/reschedule/?$",
        AppointmentRescheduleView.as_view(),
        name="appointment-reschedule",
    ),
    re_path(
        rf"^appointments/{_UUID.format('appointment_id')}/no-show/?$",
        AppointmentNoShowView.as_view(),
        name="appointment-no-show",
    ),
    re_path(r"^my-appointments/available-slots/?$", MyAvailableSlotsView.as_view(), name="my-appointment-slots"),
    re_path(r"^my-appointments/?$", MyAppointmentListCreateView.as_view(), name="my-appointments"),
    re_path(
        rf"^my-appointments/{_UUID.format('appointment_id')}/?$",
        MyAppointmentDetailView.as_view(),
        name="my-appointment-detail",
    ),
    re_path(
        rf"^my-appointments/{_UUID.format('appointment_id')}/reschedule/?$",
        MyAppointmentRescheduleView.as_view(),
        name="my-appointment-reschedule",
    ),
    re_path(
        rf"^my-appointments/{_UUID.format('appointment_id')}/cancel/?$",
        MyAppointmentCancelView.as_view(),
        name="my-appointment-cancel",
    ),
    # One-way instructions (MC-033/035), tips (MC-036/011), home (MC-036).
    re_path(
        rf"^pregnancies/{_UUID.format('pregnancy_id')}/instructions/?$",
        InstructionListCreateView.as_view(),
        name="pregnancy-instructions",
    ),
    re_path(
        rf"^pregnancies/{_UUID.format('pregnancy_id')}/instructions/{_UUID.format('instruction_id')}/?$",
        InstructionDetailView.as_view(),
        name="pregnancy-instruction-detail",
    ),
    re_path(r"^my-instructions/?$", MyInstructionListView.as_view(), name="my-instructions"),
    re_path(
        rf"^my-instructions/{_UUID.format('instruction_id')}/read/?$",
        MyInstructionReadView.as_view(),
        name="my-instruction-read",
    ),
    re_path(r"^my-tips/?$", MyTipsView.as_view(), name="my-tips"),
    re_path(r"^my-home/?$", MyHomeView.as_view(), name="my-home"),
]

# Phase 10A: the NGO portal, its public application, the console's NGO review,
# her "Apply for a Band", and a hospital applying for a patient.
_ID = r"[0-9a-f-]{36}"
ngo_urlpatterns = [
    # Public (no sign-in): the multipart application form.
    re_path(r"^ngo-applications/?$", NgoApplicationView.as_view(), name="ngo-applications"),
    # Her app: NGOs running a band programme in her area, and her applications.
    re_path(r"^ngos/?$", NgoDirectoryView.as_view(), name="ngo-directory"),
    re_path(r"^my-band-applications/?$", MyBandApplicationView.as_view(), name="my-band-applications"),
    # The hospital: apply for one of its patients.
    re_path(r"^band-applications/?$", HospitalBandApplicationView.as_view(), name="hospital-band-applications"),
    # Platform Admin -- NGO Applications.
    re_path(r"^platform-admin/ngos/?$", NgoListView.as_view(), name="platform-admin-ngos"),
    re_path(rf"^platform-admin/ngos/(?P<ngo_id>{_ID})/?$", NgoDetailView.as_view(), name="platform-admin-ngo-detail"),
    *[
        re_path(
            rf"^platform-admin/ngos/(?P<ngo_id>{_ID})/{slug}/?$",
            NgoDecisionView.as_view(decision_action=action),
            name=f"platform-admin-ngo-{slug}",
        )
        for slug, action in (
            ("start-review", "start_review"),
            ("approve", "approve"),
            ("reject", "reject"),
            ("suspend", "suspend"),
            ("reactivate", "reactivate"),
        )
    ],
    re_path(
        rf"^platform-admin/ngos/(?P<ngo_id>{_ID})/request-info/?$",
        NgoInfoRequestView.as_view(),
        name="platform-admin-ngo-request-info",
    ),
    re_path(
        rf"^platform-admin/ngos/(?P<ngo_id>{_ID})/documents/(?P<document_id>{_ID})/verify/?$",
        NgoDocumentDecisionView.as_view(verify=True),
        name="platform-admin-ngo-document-verify",
    ),
    re_path(
        rf"^platform-admin/ngos/(?P<ngo_id>{_ID})/documents/(?P<document_id>{_ID})/reject/?$",
        NgoDocumentDecisionView.as_view(verify=False),
        name="platform-admin-ngo-document-reject",
    ),
    re_path(
        rf"^platform-admin/ngos/(?P<ngo_id>{_ID})/documents/(?P<document_id>{_ID})/file-link/?$",
        NgoDocumentFileLinkView.as_view(),
        name="platform-admin-ngo-document-file-link",
    ),
    # The NGO portal (ngo_admin / ngo_coordinator).
    re_path(r"^ngo/profile/?$", NgoProfileView.as_view(), name="ngo-profile"),
    re_path(r"^ngo/dashboard/?$", NgoDashboardView.as_view(), name="ngo-dashboard"),
    re_path(r"^ngo/members/?$", MemberListView.as_view(), name="ngo-members"),
    re_path(rf"^ngo/members/(?P<member_id>{_ID})/?$", MemberDetailView.as_view(), name="ngo-member-detail"),
    *[
        re_path(
            rf"^ngo/members/(?P<member_id>{_ID})/{action}/?$",
            MemberActionView.as_view(member_action=action),
            name=f"ngo-member-{action}",
        )
        for action in ("resend-invite", "deactivate", "reactivate")
    ],
    re_path(r"^ngo/service-areas/?$", ServiceAreaListView.as_view(), name="ngo-service-areas"),
    re_path(
        rf"^ngo/service-areas/(?P<area_id>{_ID})/?$", ServiceAreaDetailView.as_view(), name="ngo-service-area-detail"
    ),
    re_path(r"^ngo/hospitals/?$", NgoHospitalPickerView.as_view(), name="ngo-hospitals"),
    re_path(r"^ngo/bands/?$", NgoBandListView.as_view(), name="ngo-bands"),
    re_path(rf"^ngo/bands/(?P<band_id>{_ID})/?$", NgoBandDetailView.as_view(), name="ngo-band-detail"),
    *[
        re_path(
            rf"^ngo/bands/(?P<band_id>{_ID})/{action}/?$",
            NgoBandActionView.as_view(band_action=action),
            name=f"ngo-band-{action}",
        )
        for action in ("lend", "recall", "return", "restock", "retire")
    ],
    re_path(r"^ngo/band-applications/?$", NgoApplicationListView.as_view(), name="ngo-band-applications"),
    re_path(
        rf"^ngo/band-applications/(?P<application_id>{_ID})/?$",
        NgoApplicationDetailView.as_view(),
        name="ngo-band-application-detail",
    ),
    *[
        re_path(
            rf"^ngo/band-applications/(?P<application_id>{_ID})/{action}/?$",
            NgoApplicationActionView.as_view(application_action=action),
            name=f"ngo-band-application-{action}",
        )
        for action in ("approve", "reject", "allocate")
    ],
    re_path(r"^ngo/tasks/?$", NgoTaskListView.as_view(), name="ngo-tasks"),
    re_path(rf"^ngo/tasks/(?P<task_id>{_ID})/?$", NgoTaskDetailView.as_view(), name="ngo-task-detail"),
    re_path(rf"^ngo/tasks/(?P<task_id>{_ID})/complete/?$", NgoTaskCompleteView.as_view(), name="ngo-task-complete"),
]

# Phase 10B: emergencies (her SOS, a hospital's request, the NGO's response),
# ambulances and crews, camps, programmes, beneficiaries, reports, coordination
# notes, NGO settings and NGO members' notifications.
phase_10b_urlpatterns = [
    # Her app.
    re_path(r"^my-emergency/?$", MyEmergencyView.as_view(), name="my-emergency"),
    re_path(r"^my-emergency/sos/?$", MySosView.as_view(), name="my-emergency-sos"),
    re_path(r"^my-emergency/cancel/?$", MySosCancelView.as_view(), name="my-emergency-cancel"),
    re_path(r"^health-camps/?$", NearbyCampListView.as_view(), name="health-camps"),
    # The hospital.
    re_path(r"^emergencies/?$", HospitalEmergencyListView.as_view(), name="emergencies"),
    re_path(rf"^emergencies/(?P<case_id>{_ID})/?$", HospitalEmergencyDetailView.as_view(), name="emergency-detail"),
    *[
        re_path(
            rf"^emergencies/(?P<case_id>{_ID})/{action}/?$",
            HospitalEmergencyActionView.as_view(case_action=action),
            name=f"emergency-{action}",
        )
        for action in ("cancel", "close")
    ],
    re_path(r"^coordination-notes/?$", HospitalCoordinationNoteView.as_view(), name="coordination-notes"),
    # The NGO portal.
    re_path(r"^ngo/settings/?$", NgoSettingsView.as_view(), name="ngo-settings"),
    re_path(r"^ngo/notifications/?$", NgoNotificationListView.as_view(), name="ngo-notifications"),
    re_path(
        r"^ngo/notifications/unread-count/?$",
        NgoNotificationUnreadCountView.as_view(),
        name="ngo-notification-unread-count",
    ),
    re_path(
        r"^ngo/notifications/mark-all-read/?$",
        NgoNotificationMarkAllReadView.as_view(),
        name="ngo-notification-mark-all-read",
    ),
    re_path(
        rf"^ngo/notifications/(?P<notification_id>{_ID})/mark-read/?$",
        NgoNotificationMarkReadView.as_view(),
        name="ngo-notification-mark-read",
    ),
    re_path(
        r"^ngo/notification-preferences/?$",
        NgoNotificationPreferenceView.as_view(),
        name="ngo-notification-preferences",
    ),
    re_path(r"^ngo/emergencies/?$", NgoEmergencyListView.as_view(), name="ngo-emergencies"),
    re_path(rf"^ngo/emergencies/(?P<case_id>{_ID})/?$", NgoEmergencyDetailView.as_view(), name="ngo-emergency-detail"),
    *[
        re_path(
            rf"^ngo/emergencies/(?P<case_id>{_ID})/{slug}/?$",
            NgoEmergencyActionView.as_view(case_action=action),
            name=f"ngo-emergency-{slug}",
        )
        for slug, action in (
            ("accept", "accept"),
            ("decline", "decline"),
            ("dispatch", "dispatch"),
            ("en-route", "en_route"),
            ("arrive", "arrive"),
            ("hand-over", "hand_over"),
            ("eta", "eta"),
            ("destination", "destination"),
            ("close", "close"),
            ("cancel", "cancel"),
        )
    ],
    re_path(r"^ngo/coordination-notes/?$", NgoCoordinationNoteView.as_view(), name="ngo-coordination-notes"),
    re_path(r"^ngo/ambulances/?$", AmbulanceListView.as_view(), name="ngo-ambulances"),
    re_path(
        rf"^ngo/ambulances/(?P<ambulance_id>{_ID})/?$", AmbulanceDetailView.as_view(), name="ngo-ambulance-detail"
    ),
    re_path(
        rf"^ngo/ambulances/(?P<ambulance_id>{_ID})/deactivate/?$",
        AmbulanceDeactivateView.as_view(),
        name="ngo-ambulance-deactivate",
    ),
    re_path(r"^ngo/crew/?$", CrewListView.as_view(), name="ngo-crew"),
    re_path(rf"^ngo/crew/(?P<crew_id>{_ID})/?$", CrewDetailView.as_view(), name="ngo-crew-detail"),
    re_path(rf"^ngo/crew/(?P<crew_id>{_ID})/deactivate/?$", CrewDeactivateView.as_view(), name="ngo-crew-deactivate"),
    re_path(r"^ngo/camps/?$", CampListView.as_view(), name="ngo-camps"),
    re_path(rf"^ngo/camps/(?P<camp_id>{_ID})/?$", CampDetailView.as_view(), name="ngo-camp-detail"),
    *[
        re_path(
            rf"^ngo/camps/(?P<camp_id>{_ID})/{action}/?$",
            CampActionView.as_view(camp_action=action),
            name=f"ngo-camp-{action}",
        )
        for action in ("complete", "cancel")
    ],
    re_path(r"^ngo/programmes/?$", ProgrammeListView.as_view(), name="ngo-programmes"),
    re_path(
        rf"^ngo/programmes/(?P<programme_id>{_ID})/?$", ProgrammeDetailView.as_view(), name="ngo-programme-detail"
    ),
    re_path(
        rf"^ngo/programmes/(?P<programme_id>{_ID})/close/?$",
        ProgrammeCloseView.as_view(),
        name="ngo-programme-close",
    ),
    re_path(r"^ngo/beneficiaries/?$", BeneficiaryListView.as_view(), name="ngo-beneficiaries"),
    re_path(
        rf"^ngo/beneficiaries/(?P<beneficiary_id>{_ID})/?$",
        BeneficiaryDetailView.as_view(),
        name="ngo-beneficiary-detail",
    ),
    re_path(
        rf"^ngo/beneficiaries/(?P<beneficiary_id>{_ID})/exit/?$",
        BeneficiaryExitView.as_view(),
        name="ngo-beneficiary-exit",
    ),
    re_path(r"^ngo/reports/?$", ReportView.as_view(), name="ngo-reports"),
    re_path(r"^ngo/reports/export/?$", ReportExportView.as_view(), name="ngo-reports-export"),
]

# Phase 11: patient transfer between hospitals (D24). Under /api/patient-transfers
# and /api/transferred-patients, both on AuditLogMiddleware's PHI prefixes.
phase_11_urlpatterns = [
    re_path(r"^patient-transfers/?$", TransferListCreateView.as_view(), name="patient-transfers"),
    re_path(r"^patient-transfers/outgoing/?$", OutgoingTransferListView.as_view(), name="patient-transfers-out"),
    re_path(r"^patient-transfers/incoming/?$", IncomingTransferListView.as_view(), name="patient-transfers-in"),
    re_path(rf"^patient-transfers/(?P<transfer_id>{_ID})/?$", TransferDetailView.as_view(), name="patient-transfer"),
    re_path(
        rf"^patient-transfers/(?P<transfer_id>{_ID})/accept/?$",
        TransferAcceptView.as_view(),
        name="patient-transfer-accept",
    ),
    re_path(
        rf"^patient-transfers/(?P<transfer_id>{_ID})/decline/?$",
        TransferDeclineView.as_view(),
        name="patient-transfer-decline",
    ),
    re_path(
        rf"^patient-transfers/(?P<transfer_id>{_ID})/cancel/?$",
        TransferCancelView.as_view(),
        name="patient-transfer-cancel",
    ),
    re_path(r"^transferred-patients/?$", TransferredPatientListView.as_view(), name="transferred-patients"),
    re_path(
        rf"^transferred-patients/(?P<snapshot_id>{_ID})/?$",
        TransferredPatientDetailView.as_view(),
        name="transferred-patient",
    ),
    re_path(
        rf"^transferred-patients/(?P<snapshot_id>{_ID})/readings/?$",
        TransferredPatientReadingsView.as_view(),
        name="transferred-patient-readings",
    ),
    re_path(r"^my-hospital/?$", MyHospitalView.as_view(), name="my-hospital"),
]

# Phase 12: the hospital's reports, exports and the clinician's population
# insight. Under /api/reports, on AuditLogMiddleware's PHI prefixes (the
# patient-list export names every patient).
phase_12_urlpatterns = [
    re_path(r"^reports/executive/?$", ExecutiveReportView.as_view(), name="report-executive"),
    re_path(r"^reports/anc-indicators/?$", AncIndicatorsView.as_view(), name="report-anc-indicators"),
    re_path(r"^reports/exports/?$", ExportListCreateView.as_view(), name="report-exports"),
    re_path(rf"^reports/exports/(?P<export_id>{_ID})/?$", ExportDetailView.as_view(), name="report-export"),
    re_path(r"^reports/population-insight/?$", PopulationInsightView.as_view(), name="report-population-insight"),
]

# Phase 13: data rights -- her data export and account closure (mobile), the
# hospital administrator's and the platform admin's closure decisions (web).
# On AuditLogMiddleware's PHI prefixes (the export is her whole record; a
# closure names the account).
phase_13_urlpatterns = [
    re_path(r"^my-data-export/?$", MyDataExportView.as_view(), name="my-data-export"),
    re_path(r"^my-account/closure/?$", MyAccountClosureView.as_view(), name="my-account-closure"),
    re_path(r"^account-closures/?$", AccountClosureListView.as_view(), name="account-closures"),
    re_path(
        rf"^account-closures/(?P<closure_id>{_ID})/?$", AccountClosureDetailView.as_view(), name="account-closure"
    ),
    re_path(
        rf"^account-closures/(?P<closure_id>{_ID})/complete/?$",
        AccountClosureCompleteView.as_view(),
        name="account-closure-complete",
    ),
    re_path(
        rf"^account-closures/(?P<closure_id>{_ID})/reject/?$",
        AccountClosureRejectView.as_view(),
        name="account-closure-reject",
    ),
    re_path(
        r"^platform-admin/account-closures/?$",
        ConsoleAccountClosureListView.as_view(),
        name="console-account-closures",
    ),
    re_path(
        rf"^platform-admin/account-closures/(?P<closure_id>{_ID})/?$",
        ConsoleAccountClosureDetailView.as_view(),
        name="console-account-closure",
    ),
    re_path(
        rf"^platform-admin/account-closures/(?P<closure_id>{_ID})/complete/?$",
        ConsoleAccountClosureCompleteView.as_view(),
        name="console-account-closure-complete",
    ),
    re_path(
        rf"^platform-admin/account-closures/(?P<closure_id>{_ID})/reject/?$",
        ConsoleAccountClosureRejectView.as_view(),
        name="console-account-closure-reject",
    ),
]

# Phase 16: feature switches (console + the hospital's own read-only view),
# the pregnancy history prefill, and the structured antenatal visit.
phase_16_urlpatterns = [
    re_path(r"^platform-admin/features/?$", FeatureCatalogueView.as_view(), name="platform-admin-features"),
    re_path(
        rf"^platform-admin/hospitals/(?P<organization_id>{_ID})/features/?$",
        HospitalFeatureListView.as_view(),
        name="platform-admin-hospital-features",
    ),
    re_path(
        rf"^platform-admin/hospitals/(?P<organization_id>{_ID})/features/(?P<key>[a-z_]{{1,50}})/?$",
        HospitalFeatureSwitchView.as_view(),
        name="platform-admin-hospital-feature",
    ),
    re_path(r"^organization/me/features/?$", MyFeaturesView.as_view(), name="organization-me-features"),
    re_path(
        rf"^patients/(?P<patient_id>{_ID})/pregnancies/prefill/?$",
        PregnancyPrefillView.as_view(),
        name="patient-pregnancy-prefill",
    ),
    re_path(
        rf"^pregnancies/(?P<pregnancy_id>{_ID})/visits/?$",
        PregnancyVisitListCreateView.as_view(),
        name="pregnancy-visits",
    ),
    re_path(rf"^visits/(?P<visit_id>{_ID})/?$", VisitDetailView.as_view(), name="visit-detail"),
    re_path(
        rf"^pregnancies/(?P<pregnancy_id>{_ID})/weight-gain/?$",
        WeightGainView.as_view(),
        name="pregnancy-weight-gain",
    ),
    re_path(r"^my-visits/?$", MyVisitListView.as_view(), name="my-visits"),
]

# Phase 17: the WHO contact schedule (staff + hers), clinical reminders, the
# task inbox and shift handovers, and the alert response-time report.
_REMINDER_CODE = r"(?P<code>[a-z_]{1,30})"
phase_17_urlpatterns = [
    re_path(
        rf"^pregnancies/(?P<pregnancy_id>{_ID})/anc-schedule/?$",
        AncScheduleView.as_view(),
        name="pregnancy-anc-schedule",
    ),
    re_path(r"^my-anc-schedule/?$", MyAncScheduleView.as_view(), name="my-anc-schedule"),
    re_path(
        rf"^pregnancies/(?P<pregnancy_id>{_ID})/reminders/?$",
        PregnancyReminderListView.as_view(),
        name="pregnancy-reminders",
    ),
    re_path(
        rf"^pregnancies/(?P<pregnancy_id>{_ID})/reminders/{_REMINDER_CODE}/actions/?$",
        ReminderActionView.as_view(),
        name="pregnancy-reminder-actions",
    ),
    re_path(
        rf"^pregnancies/(?P<pregnancy_id>{_ID})/reminders/{_REMINDER_CODE}/task/?$",
        ReminderTaskView.as_view(),
        name="pregnancy-reminder-task",
    ),
    re_path(r"^tasks/?$", TaskListCreateView.as_view(), name="tasks"),
    re_path(rf"^tasks/(?P<task_id>{_ID})/?$", TaskDetailView.as_view(), name="task-detail"),
    re_path(rf"^tasks/(?P<task_id>{_ID})/complete/?$", TaskCompleteView.as_view(), name="task-complete"),
    re_path(rf"^tasks/(?P<task_id>{_ID})/cancel/?$", TaskCancelView.as_view(), name="task-cancel"),
    re_path(r"^handovers/prefill/?$", HandoverPrefillView.as_view(), name="handover-prefill"),
    re_path(r"^handovers/?$", HandoverListCreateView.as_view(), name="handovers"),
    re_path(rf"^handovers/(?P<handover_id>{_ID})/?$", HandoverDetailView.as_view(), name="handover-detail"),
    re_path(rf"^handovers/(?P<handover_id>{_ID})/submit/?$", HandoverSubmitView.as_view(), name="handover-submit"),
    re_path(
        rf"^handovers/(?P<handover_id>{_ID})/acknowledge/?$",
        HandoverAcknowledgeView.as_view(),
        name="handover-acknowledge",
    ),
    re_path(r"^reports/alert-response/?$", AlertResponseView.as_view(), name="report-alert-response"),
]

# Phase 18: the birth, postnatal schedule and discharge; EPDS / PHQ-9
# screening; printable antenatal card and discharge summary.
phase_18_urlpatterns = [
    re_path(
        rf"^pregnancies/(?P<pregnancy_id>{_ID})/birth-record/?$",
        BirthRecordView.as_view(),
        name="pregnancy-birth-record",
    ),
    re_path(
        rf"^pregnancies/(?P<pregnancy_id>{_ID})/pnc-schedule/?$",
        PncScheduleView.as_view(),
        name="pregnancy-pnc-schedule",
    ),
    re_path(
        rf"^pregnancies/(?P<pregnancy_id>{_ID})/discharge/?$",
        DischargeView.as_view(),
        name="pregnancy-discharge",
    ),
    re_path(r"^my-birth-record/?$", MyBirthRecordView.as_view(), name="my-birth-record"),
    re_path(
        rf"^pregnancies/(?P<pregnancy_id>{_ID})/mental-health-screenings/?$",
        PregnancyScreeningListCreateView.as_view(),
        name="pregnancy-mental-health-screenings",
    ),
    re_path(
        rf"^mental-health-screenings/(?P<screening_id>{_ID})/?$",
        ScreeningDetailView.as_view(),
        name="mental-health-screening-detail",
    ),
    re_path(
        rf"^mental-health-screenings/(?P<screening_id>{_ID})/follow-ups/?$",
        ScreeningFollowUpView.as_view(),
        name="mental-health-screening-follow-ups",
    ),
    re_path(r"^meta/screening-instruments/?$", InstrumentListView.as_view(), name="meta-screening-instruments"),
    re_path(
        r"^meta/screening-instruments/(?P<code>[a-z0-9]{1,10})/?$",
        InstrumentDetailView.as_view(),
        name="meta-screening-instrument",
    ),
    re_path(
        r"^my-mental-health-screenings/?$",
        MyScreeningListCreateView.as_view(),
        name="my-mental-health-screenings",
    ),
    re_path(
        rf"^pregnancies/(?P<pregnancy_id>{_ID})/printouts/?$",
        PregnancyPrintoutCreateView.as_view(),
        name="pregnancy-printouts",
    ),
    re_path(rf"^printouts/(?P<printout_id>{_ID})/?$", PrintoutDetailView.as_view(), name="printout-detail"),
    re_path(r"^my-printouts/?$", MyPrintoutListCreateView.as_view(), name="my-printouts"),
    re_path(rf"^my-printouts/(?P<printout_id>{_ID})/?$", MyPrintoutDetailView.as_view(), name="my-printout-detail"),
]

# Phase 19: her app's companions (baby-movement log, contraction sessions,
# birth plan), read-only family access, and teleconsult join links.
phase_19_urlpatterns = [
    re_path(r"^my-fetal-movements/?$", MyFetalMovementListCreateView.as_view(), name="my-fetal-movements"),
    re_path(r"^my-contractions/?$", MyContractionListCreateView.as_view(), name="my-contractions"),
    re_path(r"^my-birth-plan/?$", MyBirthPlanView.as_view(), name="my-birth-plan"),
    re_path(
        r"^meta/fetal-movement-guidance/?$", FetalMovementGuidanceView.as_view(), name="meta-fetal-movement-guidance"
    ),
    re_path(r"^meta/labour-guidance/?$", LabourGuidanceView.as_view(), name="meta-labour-guidance"),
    re_path(
        rf"^pregnancies/(?P<pregnancy_id>{_ID})/fetal-movements/?$",
        PregnancyFetalMovementListView.as_view(),
        name="pregnancy-fetal-movements",
    ),
    re_path(
        rf"^pregnancies/(?P<pregnancy_id>{_ID})/contraction-sessions/?$",
        PregnancyContractionListView.as_view(),
        name="pregnancy-contraction-sessions",
    ),
    re_path(
        rf"^pregnancies/(?P<pregnancy_id>{_ID})/birth-plan/?$",
        PregnancyBirthPlanView.as_view(),
        name="pregnancy-birth-plan",
    ),
    re_path(
        rf"^pregnancies/(?P<pregnancy_id>{_ID})/birth-plan/review/?$",
        PregnancyBirthPlanReviewView.as_view(),
        name="pregnancy-birth-plan-review",
    ),
    re_path(r"^my-family-access/?$", MyFamilyAccessListCreateView.as_view(), name="my-family-access"),
    re_path(
        rf"^my-family-access/(?P<grant_id>{_ID})/?$",
        MyFamilyAccessDetailView.as_view(),
        name="my-family-access-detail",
    ),
    re_path(
        rf"^my-family-access/(?P<grant_id>{_ID})/revoke/?$",
        MyFamilyAccessRevokeView.as_view(),
        name="my-family-access-revoke",
    ),
    re_path(
        rf"^my-family-access/(?P<grant_id>{_ID})/resend/?$",
        MyFamilyAccessResendView.as_view(),
        name="my-family-access-resend",
    ),
    re_path(r"^family/invitations/verify/?$", FamilyInvitationVerifyView.as_view(), name="family-invitation-verify"),
    re_path(r"^family/invitations/accept/?$", FamilyInvitationAcceptView.as_view(), name="family-invitation-accept"),
    re_path(r"^family/?$", FamilyListView.as_view(), name="family-list"),
    re_path(rf"^family/(?P<grant_id>{_ID})/summary/?$", FamilySummaryView.as_view(), name="family-summary"),
    re_path(
        rf"^family/(?P<grant_id>{_ID})/(?P<scope>[a-z_]{{1,30}})/?$",
        FamilySectionView.as_view(),
        name="family-section",
    ),
    re_path(
        rf"^appointments/(?P<appointment_id>{_ID})/join/?$", AppointmentJoinView.as_view(), name="appointment-join"
    ),
    re_path(
        rf"^my-appointments/(?P<appointment_id>{_ID})/join/?$",
        MyAppointmentJoinView.as_view(),
        name="my-appointment-join",
    ),
]

# Phase 20: the content console (overrides with approval), public consent
# texts and crisis helplines, her weekly content; announcements and the
# support desk.
_TYPE = r"(?P<type_code>[a-z_]{1,40})"
_KEY = r"(?P<key>[A-Za-z0-9_.-]{1,80})"
_CONTENT = rf"^platform-admin/content/{_TYPE}/{_KEY}"
phase_20_urlpatterns = [
    re_path(r"^platform-admin/content/?$", ContentTypeListView.as_view(), name="platform-admin-content"),
    re_path(rf"{_CONTENT}/?$", ContentKeyDetailView.as_view(), name="platform-admin-content-key"),
    re_path(rf"{_CONTENT}/versions/?$", ContentVersionListView.as_view(), name="platform-admin-content-versions"),
    re_path(
        rf"{_CONTENT}/versions/(?P<version_id>{_ID})/?$",
        ContentVersionDetailView.as_view(),
        name="platform-admin-content-version",
    ),
    *[
        re_path(
            rf"{_CONTENT}/versions/(?P<version_id>{_ID})/{slug}/?$",
            view.as_view(),
            name=f"platform-admin-content-version-{slug}",
        )
        for slug, view in (
            ("submit", ContentSubmitView),
            ("approve", ContentApproveView),
            ("reject", ContentRejectView),
            ("publish", ContentPublishView),
            ("retire", ContentRetireView),
            ("preview", ContentPreviewView),
        )
    ],
    re_path(rf"{_CONTENT}/audio/?$", ContentAudioUploadView.as_view(), name="platform-admin-content-audio"),
    re_path(r"^meta/consent-texts/?$", ConsentTextListView.as_view(), name="meta-consent-texts"),
    re_path(r"^meta/crisis-helplines/?$", CrisisHelplineView.as_view(), name="meta-crisis-helplines"),
    re_path(r"^my-weekly-content/?$", MyWeeklyContentView.as_view(), name="my-weekly-content"),
    # Support desk: hospital staff and NGO members.
    re_path(r"^support/tickets/?$", TicketListCreateView.as_view(), name="support-tickets"),
    re_path(rf"^support/tickets/(?P<ticket_id>{_ID})/?$", TicketDetailView.as_view(), name="support-ticket"),
    re_path(
        rf"^support/tickets/(?P<ticket_id>{_ID})/messages/?$",
        TicketMessageView.as_view(),
        name="support-ticket-messages",
    ),
    re_path(
        rf"^support/tickets/(?P<ticket_id>{_ID})/close/?$", TicketCloseView.as_view(), name="support-ticket-close"
    ),
    # Announcements: every signed-in account.
    re_path(r"^announcements/?$", AnnouncementListView.as_view(), name="announcements"),
    re_path(
        rf"^announcements/(?P<announcement_id>{_ID})/dismiss/?$",
        AnnouncementDismissView.as_view(),
        name="announcement-dismiss",
    ),
    # The console: support desk, announcements, its own notification feed.
    re_path(r"^platform-admin/support/tickets/?$", ConsoleTicketListView.as_view(), name="platform-admin-tickets"),
    re_path(
        rf"^platform-admin/support/tickets/(?P<ticket_id>{_ID})/?$",
        ConsoleTicketDetailView.as_view(),
        name="platform-admin-ticket",
    ),
    *[
        re_path(
            rf"^platform-admin/support/tickets/(?P<ticket_id>{_ID})/{slug}/?$",
            view.as_view(),
            name=f"platform-admin-ticket-{slug}",
        )
        for slug, view in (
            ("assign", ConsoleTicketAssignView),
            ("messages", ConsoleTicketMessageView),
            ("status", ConsoleTicketStatusView),
            ("redact", ConsoleTicketRedactView),
        )
    ],
    re_path(
        r"^platform-admin/announcements/?$", ConsoleAnnouncementListView.as_view(), name="platform-admin-announcements"
    ),
    re_path(
        rf"^platform-admin/announcements/(?P<announcement_id>{_ID})/?$",
        ConsoleAnnouncementDetailView.as_view(),
        name="platform-admin-announcement",
    ),
    re_path(
        rf"^platform-admin/announcements/(?P<announcement_id>{_ID})/publish/?$",
        ConsoleAnnouncementPublishView.as_view(),
        name="platform-admin-announcement-publish",
    ),
    re_path(
        rf"^platform-admin/announcements/(?P<announcement_id>{_ID})/withdraw/?$",
        ConsoleAnnouncementWithdrawView.as_view(),
        name="platform-admin-announcement-withdraw",
    ),
    re_path(
        r"^platform-admin/notifications/?$",
        PlatformNotificationListView.as_view(),
        name="platform-admin-notifications",
    ),
    re_path(
        r"^platform-admin/notifications/unread-count/?$",
        PlatformNotificationUnreadCountView.as_view(),
        name="platform-admin-notifications-unread-count",
    ),
    re_path(
        r"^platform-admin/notifications/mark-all-read/?$",
        PlatformNotificationMarkAllReadView.as_view(),
        name="platform-admin-notifications-mark-all-read",
    ),
    re_path(
        rf"^platform-admin/notifications/(?P<notification_id>{_ID})/mark-read/?$",
        PlatformNotificationMarkReadView.as_view(),
        name="platform-admin-notification-mark-read",
    ),
]

# Phase 21: NGO field work -- the field app (/ngo/field/: field workers,
# coordinators, admins), the portal's community screens, the receiving
# hospital's referral inbox, her app's NGO records, and feedback surveys.
_FIELD = "^ngo/field"
phase_21_urlpatterns = [
    re_path(rf"{_FIELD}/bootstrap/?$", FieldBootstrapView.as_view(), name="ngo-field-bootstrap"),
    re_path(rf"{_FIELD}/sync/?$", FieldSyncView.as_view(), name="ngo-field-sync"),
    re_path(rf"{_FIELD}/changes/?$", FieldChangesView.as_view(), name="ngo-field-changes"),
    re_path(
        rf"{_FIELD}/members/(?P<member_id>{_ID})/link-code/?$",
        FieldMemberLinkCodeView.as_view(),
        name="ngo-field-member-link-code",
    ),
    re_path(rf"{_FIELD}/referrals/?$", FieldReferralListView.as_view(), name="ngo-field-referrals"),
    re_path(
        rf"{_FIELD}/referrals/(?P<referral_id>{_ID})/?$",
        FieldReferralDetailView.as_view(),
        name="ngo-field-referral",
    ),
    re_path(rf"{_FIELD}/hospitals/?$", FieldHospitalListView.as_view(), name="ngo-field-hospitals"),
    # The NGO portal (admin and coordinator).
    re_path(r"^ngo/community-members/?$", CommunityMemberListView.as_view(), name="ngo-community-members"),
    re_path(
        rf"^ngo/community-members/(?P<member_id>{_ID})/?$",
        CommunityMemberDetailView.as_view(),
        name="ngo-community-member",
    ),
    re_path(
        rf"^ngo/community-members/(?P<member_id>{_ID})/assign/?$",
        CommunityMemberAssignView.as_view(),
        name="ngo-community-member-assign",
    ),
    re_path(
        rf"^ngo/community-members/(?P<member_id>{_ID})/consent/?$",
        CommunityMemberConsentView.as_view(),
        name="ngo-community-member-consent",
    ),
    re_path(r"^ngo/home-visits/?$", HomeVisitListView.as_view(), name="ngo-home-visits"),
    re_path(rf"^ngo/home-visits/(?P<visit_id>{_ID})/?$", HomeVisitDetailView.as_view(), name="ngo-home-visit"),
    re_path(r"^ngo/visit-checklists/?$", ChecklistListView.as_view(), name="ngo-visit-checklists"),
    re_path(
        rf"^ngo/visit-checklists/(?P<checklist_id>{_ID})/?$",
        ChecklistDetailView.as_view(),
        name="ngo-visit-checklist",
    ),
    *[
        re_path(
            rf"^ngo/visit-checklists/(?P<checklist_id>{_ID})/{slug}/?$",
            ChecklistActionView.as_view(checklist_action=slug),
            name=f"ngo-visit-checklist-{slug}",
        )
        for slug in ("publish", "retire")
    ],
    re_path(r"^ngo/referrals/?$", NgoReferralListView.as_view(), name="ngo-referrals"),
    re_path(rf"^ngo/referrals/(?P<referral_id>{_ID})/?$", NgoReferralDetailView.as_view(), name="ngo-referral"),
    re_path(
        rf"^ngo/referrals/(?P<referral_id>{_ID})/cancel/?$",
        NgoReferralCancelView.as_view(),
        name="ngo-referral-cancel",
    ),
    re_path(r"^ngo/surveys/?$", SurveyListView.as_view(), name="ngo-surveys"),
    re_path(rf"^ngo/surveys/(?P<survey_id>{_ID})/?$", SurveyDetailView.as_view(), name="ngo-survey"),
    *[
        re_path(
            rf"^ngo/surveys/(?P<survey_id>{_ID})/{slug}/?$",
            SurveyActionView.as_view(survey_action=slug),
            name=f"ngo-survey-{slug}",
        )
        for slug in ("open", "close")
    ],
    re_path(rf"^ngo/surveys/(?P<survey_id>{_ID})/results/?$", SurveyResultsView.as_view(), name="ngo-survey-results"),
    # The receiving hospital.
    re_path(r"^community-referrals/?$", CommunityReferralListView.as_view(), name="community-referrals"),
    re_path(
        rf"^community-referrals/(?P<referral_id>{_ID})/?$",
        CommunityReferralDetailView.as_view(),
        name="community-referral",
    ),
    re_path(
        rf"^community-referrals/(?P<referral_id>{_ID})/acknowledge/?$",
        CommunityReferralAcknowledgeView.as_view(),
        name="community-referral-acknowledge",
    ),
    re_path(
        rf"^community-referrals/(?P<referral_id>{_ID})/outcome/?$",
        CommunityReferralOutcomeView.as_view(),
        name="community-referral-outcome",
    ),
    # Her app.
    re_path(r"^my-community/?$", MyCommunityView.as_view(), name="my-community"),
    re_path(r"^my-community/link/?$", MyCommunityLinkView.as_view(), name="my-community-link"),
    re_path(
        rf"^my-community/(?P<member_id>{_ID})/consent/?$",
        MyCommunityConsentView.as_view(),
        name="my-community-consent",
    ),
    re_path(r"^my-surveys/?$", MySurveyListView.as_view(), name="my-surveys"),
    re_path(
        rf"^my-surveys/(?P<survey_id>{_ID})/responses/?$",
        MySurveyResponseView.as_view(),
        name="my-survey-responses",
    ),
]

# Phase 22: NGO operations -- camp screening, supplies, live ambulance
# positions and the ETA (the crew's app under /ngo/field/, so a field worker
# still reaches nothing else of the NGO's), an NGO-raised emergency, the crew
# rota and training records, the donor/impact report; and a hospital site's
# coordinates (the ETA's destination).
phase_22_urlpatterns = [
    re_path(
        rf"^locations/(?P<location_id>{_ID})/coordinates/?$",
        LocationCoordinatesView.as_view(),
        name="location-coordinates",
    ),
    re_path(
        rf"^ngo/camps/(?P<camp_id>{_ID})/screenings/?$", CampScreeningListView.as_view(), name="ngo-camp-screenings"
    ),
    re_path(
        rf"^ngo/camps/(?P<camp_id>{_ID})/screenings/summary/?$",
        CampScreeningSummaryView.as_view(),
        name="ngo-camp-screening-summary",
    ),
    re_path(r"^ngo/supplies/?$", SupplyListView.as_view(), name="ngo-supplies"),
    re_path(r"^ngo/supplies/low-stock/?$", LowStockView.as_view(), name="ngo-supplies-low-stock"),
    re_path(rf"^ngo/supplies/(?P<item_id>{_ID})/?$", SupplyDetailView.as_view(), name="ngo-supply"),
    re_path(
        rf"^ngo/supplies/(?P<item_id>{_ID})/movements/?$",
        SupplyMovementListView.as_view(),
        name="ngo-supply-movements",
    ),
    re_path(rf"^ngo/supplies/(?P<item_id>{_ID})/retire/?$", SupplyRetireView.as_view(), name="ngo-supply-retire"),
    re_path(
        rf"^ngo/ambulances/(?P<ambulance_id>{_ID})/positions/?$",
        AmbulancePositionsView.as_view(),
        name="ngo-ambulance-positions",
    ),
    re_path(
        rf"^ngo/emergencies/(?P<case_id>{_ID})/track/?$", NgoEmergencyTrackView.as_view(), name="ngo-emergency-track"
    ),
    re_path(
        rf"^ngo/referrals/(?P<referral_id>{_ID})/emergency/?$",
        NgoReferralEmergencyView.as_view(),
        name="ngo-referral-emergency",
    ),
    re_path(r"^ngo/field/ambulance/?$", FieldAmbulanceView.as_view(), name="ngo-field-ambulance"),
    re_path(
        r"^ngo/field/ambulance/positions/?$",
        FieldAmbulancePositionsView.as_view(),
        name="ngo-field-ambulance-positions",
    ),
    re_path(r"^ngo/crew-shifts/?$", CrewShiftListView.as_view(), name="ngo-crew-shifts"),
    re_path(rf"^ngo/crew-shifts/(?P<shift_id>{_ID})/?$", CrewShiftDetailView.as_view(), name="ngo-crew-shift"),
    re_path(
        rf"^ngo/crew-shifts/(?P<shift_id>{_ID})/cancel/?$", CrewShiftCancelView.as_view(), name="ngo-crew-shift-cancel"
    ),
    re_path(r"^ngo/rota/?$", RotaView.as_view(), name="ngo-rota"),
    re_path(r"^ngo/training-records/?$", TrainingRecordListView.as_view(), name="ngo-training-records"),
    re_path(
        r"^ngo/training-records/expiring/?$", TrainingExpiringView.as_view(), name="ngo-training-records-expiring"
    ),
    re_path(
        rf"^ngo/training-records/(?P<record_id>{_ID})/?$",
        TrainingRecordDetailView.as_view(),
        name="ngo-training-record",
    ),
    *[
        re_path(
            rf"^ngo/training-records/(?P<record_id>{_ID})/{slug}/?$",
            TrainingRecordActionView.as_view(record_action=slug),
            name=f"ngo-training-record-{slug}",
        )
        for slug in ("verify", "withdraw")
    ],
    re_path(r"^ngo/reports/impact/?$", ImpactReportView.as_view(), name="ngo-impact-report"),
    re_path(r"^ngo/reports/impact/export/?$", ImpactReportExportView.as_view(), name="ngo-impact-report-export"),
]

# Phase 23: plans and billing (A1), the AI cost dashboard (A3), the security
# centre and admin IP allow-list (A6), bulk onboarding (A7), compliance and
# retention (A8). Console routes run through PlatformConsoleView (bypass,
# IsPlatformAdmin + the IP allow-list); the hospital's are scoped to its own.
phase_23_urlpatterns = [
    re_path(r"^platform-admin/plans/?$", PlanListView.as_view(), name="platform-admin-plans"),
    re_path(rf"^platform-admin/plans/(?P<plan_id>{_ID})/?$", PlanDetailView.as_view(), name="platform-admin-plan"),
    re_path(
        rf"^platform-admin/hospitals/(?P<organization_id>{_ID})/subscription/?$",
        HospitalSubscriptionView.as_view(),
        name="platform-admin-hospital-subscription",
    ),
    re_path(
        rf"^platform-admin/hospitals/(?P<target_id>{_ID})/plus/?$",
        HospitalPlusView.as_view(),
        name="platform-admin-hospital-plus",
    ),
    re_path(
        rf"^platform-admin/users/(?P<target_id>{_ID})/plus/?$",
        AccountPlusView.as_view(),
        name="platform-admin-user-plus",
    ),
    re_path(r"^platform-admin/usage/?$", UsageView.as_view(), name="platform-admin-usage"),
    re_path(r"^platform-admin/invoices/?$", InvoiceListView.as_view(), name="platform-admin-invoices"),
    re_path(
        rf"^platform-admin/invoices/(?P<invoice_id>{_ID})/?$",
        InvoiceDetailView.as_view(),
        name="platform-admin-invoice",
    ),
    *[
        re_path(
            rf"^platform-admin/invoices/(?P<invoice_id>{_ID})/{slug}/?$",
            InvoiceActionView.as_view(invoice_action=slug),
            name=f"platform-admin-invoice-{slug}",
        )
        for slug in ("issue", "mark-paid", "void")
    ],
    re_path(
        rf"^platform-admin/invoices/(?P<invoice_id>{_ID})/file-link/?$",
        InvoiceFileLinkView.as_view(),
        name="platform-admin-invoice-file-link",
    ),
    re_path(r"^platform-admin/ai-usage/?$", AIUsageView.as_view(), name="platform-admin-ai-usage"),
    re_path(r"^platform-admin/security/overview/?$", SecurityOverviewView.as_view(), name="platform-admin-security"),
    re_path(
        r"^platform-admin/security/auth-events/?$",
        AuthEventListView.as_view(),
        name="platform-admin-auth-events",
    ),
    re_path(r"^platform-admin/security/ip-rules/?$", IpRuleListView.as_view(), name="platform-admin-ip-rules"),
    re_path(
        rf"^platform-admin/security/ip-rules/(?P<rule_id>{_ID})/?$",
        IpRuleDetailView.as_view(),
        name="platform-admin-ip-rule",
    ),
    re_path(
        r"^platform-admin/activity/export/?$", ActivityExportView.as_view(), name="platform-admin-activity-export"
    ),
    re_path(
        r"^platform-admin/compliance/consents/?$",
        ConsentComplianceView.as_view(),
        name="platform-admin-compliance-consents",
    ),
    re_path(r"^platform-admin/retention/?$", RetentionListView.as_view(), name="platform-admin-retention"),
    re_path(
        r"^platform-admin/retention/(?P<key>[a-z_]{1,40})/?$",
        RetentionDetailView.as_view(),
        name="platform-admin-retention-key",
    ),
    re_path(r"^organization/me/subscription/?$", MySubscriptionView.as_view(), name="organization-subscription"),
    re_path(r"^organization/me/invoices/?$", MyInvoiceListView.as_view(), name="organization-invoices"),
    re_path(
        rf"^organization/me/invoices/(?P<invoice_id>{_ID})/?$",
        MyInvoiceDetailView.as_view(),
        name="organization-invoice",
    ),
    re_path(
        rf"^organization/me/invoices/(?P<invoice_id>{_ID})/file-link/?$",
        MyInvoiceFileLinkView.as_view(),
        name="organization-invoice-file-link",
    ),
    re_path(r"^bulk-imports/templates/?$", TemplateListView.as_view(), name="bulk-import-templates"),
    re_path(r"^bulk-imports/templates/(?P<kind>[a-z_]{1,20})/?$", TemplateView.as_view(), name="bulk-import-template"),
    re_path(r"^bulk-imports/?$", ImportListCreateView.as_view(), name="bulk-imports"),
    re_path(rf"^bulk-imports/(?P<job_id>{_ID})/?$", ImportDetailView.as_view(), name="bulk-import"),
    re_path(rf"^bulk-imports/(?P<job_id>{_ID})/run/?$", ImportRunView.as_view(), name="bulk-import-run"),
    re_path(rf"^bulk-imports/(?P<job_id>{_ID})/report/?$", ImportReportView.as_view(), name="bulk-import-report"),
]

# Care messaging (21 Dec 2026, docs/design/2026-12-21-care-messaging-design.md).
care_message_urlpatterns = [
    re_path(r"^my-messages/?$", MyMessagesView.as_view(), name="my-messages"),
    re_path(r"^my-messages/read/?$", MyMessagesReadView.as_view(), name="my-messages-read"),
    re_path(r"^care-messages/inbox/?$", CareMessageInboxView.as_view(), name="care-messages-inbox"),
    re_path(rf"^patients/(?P<patient_id>{_ID})/messages/?$", PatientMessagesView.as_view(), name="patient-messages"),
    re_path(
        rf"^patients/(?P<patient_id>{_ID})/messages/handled/?$",
        PatientMessagesHandledView.as_view(),
        name="patient-messages-handled",
    ),
]

# Her AI assistant (21 Dec 2026, docs/design/2026-12-21-patient-ai-assistant-design.md).
assistant_urlpatterns = [
    # MomCare Plus (26 Dec 2026): her plan and what is left of her day.
    re_path(r"^my-plan/?$", MyPlanView.as_view(), name="my-plan"),
    re_path(r"^my-assistant/?$", MyAssistantView.as_view(), name="my-assistant"),
    re_path(r"^my-assistant/ask/?$", MyAssistantAskView.as_view(), name="my-assistant-ask"),
]

urlpatterns = (
    router.urls
    + auth_urlpatterns
    + phase_16_urlpatterns
    + phase_17_urlpatterns
    + phase_18_urlpatterns
    + phase_19_urlpatterns
    + phase_20_urlpatterns
    + phase_21_urlpatterns
    + phase_22_urlpatterns
    + phase_23_urlpatterns
    + core_urlpatterns
    + document_urlpatterns
    + clinical_workflow_urlpatterns
    + ngo_urlpatterns
    + phase_10b_urlpatterns
    + phase_11_urlpatterns
    + phase_12_urlpatterns
    + phase_13_urlpatterns
    + assistant_urlpatterns
    + care_message_urlpatterns
)
