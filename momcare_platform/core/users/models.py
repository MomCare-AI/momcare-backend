from datetime import timedelta
from typing import ClassVar

from django.conf import settings
from django.contrib.auth.hashers import check_password, make_password
from django.contrib.auth.models import AbstractBaseUser, PermissionsMixin
from django.db import models, transaction
from django.db.models.functions import Lower
from django.utils import timezone
from django.utils.translation import gettext_lazy as _
from timezone_field import TimeZoneField

from momcare_platform.core.common.languages import SUPPORTED_LANGUAGES
from momcare_platform.core.common.models import AddressMixin, TimeStampedModel, UUIDPrimaryKeyModel
from momcare_platform.core.users.managers import UserManager


class Role(UUIDPrimaryKeyModel):
    """A platform role. Authorization keys off the stable ``code``, never the
    display ``name`` (labels may change; codes must not).

    Seeded via migration: platform_admin, hospital_admin, provider, nurse,
    care_manager, patient.
    """

    code = models.SlugField(_("code"), unique=True)
    name = models.CharField(_("name"), max_length=50)
    description = models.CharField(_("description"), max_length=255, blank=True)

    class Meta:
        ordering = ["name"]

    def __str__(self) -> str:
        return self.name


class User(UUIDPrimaryKeyModel, AbstractBaseUser, PermissionsMixin, AddressMixin):
    """Custom user for MomCare.

    Deliberately lean: identity + auth + universal profile only. Role- and
    module-specific data lives in separate profile models (``core.Staff``,
    ``core.Patient``) that extend the user, so this model stays a stable
    dependency other apps build on rather than bloat.

    ``organization`` is the tenant-scoping FK (Section 2/8 of the architecture
    blueprint): every role except platform_admin belongs to exactly one
    hospital. platform_admin users see across all hospitals, so this stays
    null for them — enforced at the service layer (not a DB constraint, since
    a plain FK can't express "required unless role == X").
    """

    GENDER_MALE = "male"
    GENDER_FEMALE = "female"
    GENDER_OTHER = "other"
    GENDER_UNKNOWN = "unknown"
    GENDER_CHOICES = [
        (GENDER_MALE, "Male"),
        (GENDER_FEMALE, "Female"),
        (GENDER_OTHER, "Other"),
        (GENDER_UNKNOWN, "Unknown"),
    ]

    # Identity
    email = models.EmailField(_("email address"), unique=True)
    username = models.CharField(
        _("username"),
        max_length=100,
        unique=True,
        null=True,
        blank=True,
    )

    # Universal profile
    # 60, matching the shared person-name rule (core/common/validators.py).
    first_name = models.CharField(_("first name"), max_length=60, blank=True)
    last_name = models.CharField(_("last name"), max_length=60, blank=True)
    phone = models.CharField(_("phone"), max_length=20, blank=True, null=True, unique=True)
    timezone = TimeZoneField(default="UTC")
    avatar = models.URLField(_("avatar"), max_length=500, blank=True)
    date_of_birth = models.DateField(_("date of birth"), null=True, blank=True)
    gender = models.CharField(_("gender"), max_length=20, choices=GENDER_CHOICES, blank=True)
    # address_line1/address_line2/city/state/postal_code/country come from AddressMixin.
    language = models.CharField(
        _("language"),
        max_length=10,
        choices=[(lang["code"], lang["name"]) for lang in SUPPORTED_LANGUAGES],
        blank=True,
        default="en",
    )

    # Tenancy — see class docstring.
    organization = models.ForeignKey(
        "organization.Organization",
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="users",
    )

    # Phase 10A: the NGO an NGO admin/coordinator belongs to. Mutually
    # exclusive with ``organization`` (an NGO user never belongs to a
    # hospital), which keeps every hospital table fail-closed for them.
    ngo = models.ForeignKey(
        "ngo.Ngo",
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="members",
    )

    # Authorization
    role = models.ForeignKey(
        "users.Role",
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="users",
    )
    locations = models.ManyToManyField(
        "locations.Location",
        blank=True,
        related_name="members",
    )

    # Status / lifecycle
    is_active = models.BooleanField(_("active"), default=True)
    is_staff = models.BooleanField(_("staff status"), default=False)
    is_email_verified = models.BooleanField(default=False)
    requires_password_reset = models.BooleanField(default=False)
    last_password_change = models.DateTimeField(null=True, blank=True)

    # Audit
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    objects = UserManager()

    USERNAME_FIELD = "email"
    REQUIRED_FIELDS: ClassVar[list[str]] = []

    class Meta:
        ordering = ["-created_at"]
        constraints = [
            # Case-insensitive uniqueness at the DB layer (guards direct ORM writes
            # that bypass the manager's normalization).
            models.UniqueConstraint(Lower("email"), name="user_email_ci_unique"),
            # Phase 10A: one tenant per account -- a hospital or an NGO, never both.
            models.CheckConstraint(
                condition=models.Q(organization__isnull=True) | models.Q(ngo__isnull=True),
                name="user_one_tenant_only",
            ),
        ]
        indexes = [models.Index(fields=["last_name"])]

    def __str__(self) -> str:
        return self.email

    @property
    def full_name(self) -> str:
        return f"{self.first_name} {self.last_name}".strip()

    def get_full_name(self) -> str:
        return self.full_name or self.email

    def get_short_name(self) -> str:
        return self.first_name or self.email

    @property
    def role_code(self) -> str | None:
        return self.role.code if self.role else None


class EmailVerificationCode(UUIDPrimaryKeyModel, TimeStampedModel):
    """A one-time code proving a self-registered patient controls the email
    address she signed up with.

    Only patient self-registration uses this — hospital owners and staff are
    identity-checked a stronger way (a human reviewer calling the licence
    number; a set-password link only the invited address can open). See
    ``PatientRegisterView`` and ``LoginView``'s own docstrings for how this
    gate fits into each.

    ``code_hash`` is never the plaintext code — hashed with the same
    machinery as a real password (``make_password``/``check_password``),
    the same discipline this codebase already applies to real passwords.
    A six-digit code is naturally low-entropy even hashed; ``max_attempts``
    and a short ``expires_at`` window are what actually make brute-forcing
    impractical, backed by the same ``auth_sensitive`` request throttle
    (5/min) already applied to every other credential-adjacent endpoint.

    At most one *live* (unconsumed, unexpired) code exists per user at a
    time — requesting a new one (register-again-while-unverified, or an
    explicit resend) invalidates any earlier code for that user first, so
    "which code is current" is never ambiguous.
    """

    MAX_ATTEMPTS = 5
    LIFETIME_MINUTES = 15

    user = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name="email_verification_codes",
    )
    code_hash = models.CharField(max_length=128)
    expires_at = models.DateTimeField()
    consumed_at = models.DateTimeField(null=True, blank=True)
    attempts = models.PositiveSmallIntegerField(default=0)

    class Meta:
        indexes = [models.Index(fields=["user", "consumed_at"])]

    @classmethod
    def issue(cls, user) -> tuple["EmailVerificationCode", str]:  # noqa: UP037 — no `from __future__ import annotations` in this file; unquoting raises NameError, the class isn't bound to its name yet while this signature evaluates
        """Invalidate this user's previous live code (if any) and issue a
        fresh one. Returns the row and the plaintext code — the only place
        the plaintext ever exists outside the email itself; nothing else
        may read it back, since only the hash is stored."""
        import secrets

        cls.objects.filter(user=user, consumed_at__isnull=True).update(consumed_at=timezone.now())
        code = "".join(secrets.choice("0123456789") for _ in range(6))
        row = cls.objects.create(
            user=user,
            code_hash=make_password(code),
            expires_at=timezone.now() + timedelta(minutes=cls.LIFETIME_MINUTES),
        )
        return row, code

    @classmethod
    def verify(cls, user, submitted_code: str) -> bool:
        """Check ``submitted_code`` against this user's current live code.

        A wrong guess still counts against ``attempts`` even though nothing
        is consumed — otherwise the attempt cap could be bypassed by simply
        never letting a guess "count". Once ``MAX_ATTEMPTS`` is reached the
        code is exhausted regardless of correctness, and she must request a
        resend (a fresh code, a fresh attempt budget).
        """
        # Locked: parallel guesses each read the same count and the cap of
        # MAX_ATTEMPTS was lost under concurrency.
        with transaction.atomic():
            row = (
                cls.objects.select_for_update()
                .filter(user=user, consumed_at__isnull=True)
                .order_by("-created_at")
                .first()
            )
            if row is None or row.expires_at < timezone.now() or row.attempts >= cls.MAX_ATTEMPTS:
                return False

            row.attempts += 1
            correct = check_password(submitted_code, row.code_hash)
            if correct or row.attempts >= cls.MAX_ATTEMPTS:
                row.consumed_at = timezone.now()
            row.save(update_fields=["attempts", "consumed_at"])
            return correct


class AuthSession(UUIDPrimaryKeyModel):
    """One signed-in device: a refresh-token *family* (Phase 4, proposal P6).

    Login starts a family; every refresh rotates its token and keeps the
    family. The family's id travels in every token it issues (the ``sid``
    claim), and ``current_jti`` names the one refresh token of the family that
    may still be used. A signed, unexpired refresh token of this family whose
    jti is *not* the current one has already been rotated away -- presenting it
    again is a replay (RFC 9700 section 4.14.2), and ends the whole session,
    because one of the two parties holding it is not the owner and the server
    cannot tell which.

    Not tenant data and not under RLS: a session is keyed by the user, holds
    no clinical content, and is read before anyone's hospital is known (the
    refresh call). Every endpoint filters it to ``user=request.user``; see
    core/users/api/sessions.py. Never deleted: a revoked session is the record
    of when and why a device was signed out.
    """

    CLIENT_WEB = "web"
    CLIENT_MOBILE = "mobile"
    CLIENT_CHOICES = [(CLIENT_WEB, "Web"), (CLIENT_MOBILE, "Mobile")]

    PLATFORM_ANDROID = "android"
    PLATFORM_IOS = "ios"
    PLATFORM_WEB = "web"
    PLATFORM_OTHER = "other"
    PLATFORM_CHOICES = [
        (PLATFORM_ANDROID, "Android"),
        (PLATFORM_IOS, "iOS"),
        (PLATFORM_WEB, "Web"),
        (PLATFORM_OTHER, "Other"),
    ]

    REVOKED_LOGOUT = "logout"
    REVOKED_BY_USER = "revoked_by_user"
    REVOKED_ALL = "signed_out_everywhere"
    REVOKED_PASSWORD = "password_changed"
    REVOKED_REPLAY = "refresh_token_replayed"
    REVOKED_ORG_ACCESS = "organization_access_denied"
    # Phase 9: platform-admin governance and two-factor changes.
    REVOKED_BY_PLATFORM_ADMIN = "revoked_by_platform_admin"
    REVOKED_ACCOUNT_SUSPENDED = "account_suspended"
    REVOKED_MFA_CHANGED = "two_factor_changed"
    # Phase 19: the woman a family member followed revoked their access.
    REVOKED_FAMILY_ACCESS = "family_access_revoked"
    REVOKED_CHOICES = [
        (REVOKED_LOGOUT, "Signed out"),
        (REVOKED_BY_USER, "Signed out from another device"),
        (REVOKED_ALL, "Signed out everywhere"),
        (REVOKED_PASSWORD, "Password changed or reset"),
        (REVOKED_REPLAY, "Refresh token used twice"),
        (REVOKED_ORG_ACCESS, "Hospital access withdrawn"),
        (REVOKED_BY_PLATFORM_ADMIN, "Signed out by the platform team"),
        (REVOKED_ACCOUNT_SUSPENDED, "Account suspended"),
        (REVOKED_MFA_CHANGED, "Two-factor sign-in changed"),
        (REVOKED_FAMILY_ACCESS, "Family access revoked"),
    ]

    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="auth_sessions")
    client_type = models.CharField(max_length=10, choices=CLIENT_CHOICES)
    device_name = models.CharField(max_length=100, blank=True)
    platform = models.CharField(max_length=10, choices=PLATFORM_CHOICES, blank=True)
    app_version = models.CharField(max_length=20, blank=True)
    # The browser's own description of itself, for a web session's "which
    # device is this" -- truncated, and nothing else about the request is kept
    # (no IP address: it is personal data the list does not need).
    user_agent = models.CharField(max_length=255, blank=True)
    current_jti = models.CharField(max_length=255)
    rotation_count = models.PositiveIntegerField(default=0)
    created_at = models.DateTimeField(auto_now_add=True)
    last_used_at = models.DateTimeField(default=timezone.now)
    expires_at = models.DateTimeField()
    revoked_at = models.DateTimeField(null=True, blank=True)
    revoked_reason = models.CharField(max_length=30, choices=REVOKED_CHOICES, blank=True)
    # Phase 9: this sign-in passed a second factor (TOTP or a recovery code).
    # What MOMCARE_PLATFORM_ADMIN_MFA_REQUIRED checks on every platform-admin
    # request, through the token's ``sid`` claim -- a property of the session,
    # so it survives refresh-token rotation without a claim to copy forward.
    mfa_verified = models.BooleanField(default=False)

    class Meta:
        ordering = ["-last_used_at"]
        indexes = [models.Index(fields=["user", "revoked_at"])]

    def __str__(self) -> str:
        return f"{self.user_id} {self.client_type} {self.device_name or self.platform}".strip()

    @property
    def is_active(self) -> bool:
        return self.revoked_at is None and self.expires_at > timezone.now()


class TOTPDevice(UUIDPrimaryKeyModel):
    """One authenticator app enrolled for one account (Phase 9, RFC 6238).

    Only platform admins can enrol (``core/users/mfa.py``); once confirmed,
    every sign-in of that account needs a code. ``last_used_step`` is the
    30-second time step of the last accepted code, so the same code cannot be
    used twice (RFC 6238 section 5.2).

    The secret is stored as is (base32): a TOTP secret has to be readable to
    check a code. The table has a platform-only RLS policy (only a
    ``bypass_rls()`` path can read it, never a hospital session) and the
    secret is shown once, at setup. Encryption at rest is a Phase 13 item.
    """

    user = models.OneToOneField(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="totp_device")
    secret = models.CharField(max_length=64)
    confirmed_at = models.DateTimeField(null=True, blank=True)
    last_used_step = models.BigIntegerField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    def __str__(self) -> str:
        return f"TOTP for {self.user_id} ({'confirmed' if self.confirmed_at else 'pending'})"

    @property
    def is_confirmed(self) -> bool:
        return self.confirmed_at is not None


class MFARecoveryCode(UUIDPrimaryKeyModel):
    """A single-use fallback for a lost phone (Phase 9).

    Only the SHA-256 of the code is kept. A plain hash is enough here, unlike a
    password: each code is 64 random bits, so there is nothing to guess from a
    dictionary, and a lookup by hash keeps verification one indexed query
    instead of ten slow password-hash checks.
    """

    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="mfa_recovery_codes")
    code_hash = models.CharField(max_length=64, unique=True)
    used_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        indexes = [models.Index(fields=["user", "used_at"])]


class AuthEvent(UUIDPrimaryKeyModel):
    """One sign-in-related event, for the security centre (Phase 16, design
    A6/X11 -- recorded now so Phase 23's dashboard starts with history).

    What happened, to which account (when it is known), the role and portal
    at the time, web or mobile, and the network the request came from cut to
    a prefix (IPv4 /24, IPv6 /48). **Never the email address**: ``email_hash``
    is HMAC-SHA256 of the lowercased address with ``SECRET_KEY``, enough to see
    that one address is being tried again and again without storing it (and
    without a plain hash anyone could reverse with a list of addresses).

    Platform-only RLS (``users.0012``, like the two-factor tables): only the
    bypass reads or writes it; a hospital session sees nothing. UPDATE is
    refused by trigger (append-only); rows older than 90 days are deleted by
    ``manage.py prune_auth_events``. Written by ``core/users/auth_events.py``.
    """

    KIND_LOGIN_SUCCEEDED = "login_succeeded"
    KIND_LOGIN_FAILED = "login_failed"
    KIND_LOGIN_LOCKED_OUT = "login_locked_out"
    KIND_MFA_FAILED = "mfa_failed"
    KIND_REFRESH_REPLAY = "refresh_replay"
    KIND_SESSION_REVOKED = "session_revoked"
    KIND_PASSWORD_RESET_REQUESTED = "password_reset_requested"
    KIND_PASSWORD_CHANGED = "password_changed"
    # Phase 23 (admin IP allow-list) writes this one.
    KIND_IP_REFUSED = "ip_refused"
    # Phase 23: two-factor sign-in turned on / off by the account itself (for
    # every role that may enrol; platform admins' changes are also in the
    # platform audit log, as since Phase 9).
    KIND_MFA_ENABLED = "mfa_enabled"
    KIND_MFA_DISABLED = "mfa_disabled"
    KIND_CHOICES = [
        (KIND_LOGIN_SUCCEEDED, "Signed in"),
        (KIND_LOGIN_FAILED, "Sign-in failed"),
        (KIND_LOGIN_LOCKED_OUT, "Sign-in locked out"),
        (KIND_MFA_FAILED, "Two-factor code refused"),
        (KIND_REFRESH_REPLAY, "Refresh token replayed"),
        (KIND_SESSION_REVOKED, "Session signed out"),
        (KIND_PASSWORD_RESET_REQUESTED, "Password reset requested"),
        (KIND_PASSWORD_CHANGED, "Password changed"),
        (KIND_IP_REFUSED, "Refused by IP rule"),
        (KIND_MFA_ENABLED, "Two-factor sign-in turned on"),
        (KIND_MFA_DISABLED, "Two-factor sign-in turned off"),
    ]

    kind = models.CharField(max_length=30, choices=KIND_CHOICES, db_index=True)
    user = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True, related_name="+"
    )
    email_hash = models.CharField(max_length=64, blank=True, db_index=True)
    role = models.CharField(max_length=50, blank=True)
    portal = models.CharField(max_length=20, blank=True)
    client_type = models.CharField(max_length=10, blank=True)
    ip_prefix = models.CharField(max_length=50, blank=True)
    # A short code saying why (``invalid_credentials``, ``inactive``,
    # ``logout``, ...): never free text, never anything the person typed.
    reason = models.CharField(max_length=40, blank=True)
    created_at = models.DateTimeField(auto_now_add=True, db_index=True)

    class Meta:
        ordering = ["-created_at"]
        indexes = [models.Index(fields=["kind", "created_at"])]

    def __str__(self) -> str:
        return f"{self.kind} {self.created_at:%Y-%m-%d %H:%M}"
