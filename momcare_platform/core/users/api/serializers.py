from django.conf import settings
from django.contrib.auth.password_validation import validate_password
from django.contrib.auth.tokens import default_token_generator
from django.core.exceptions import ValidationError as DjangoValidationError
from django.db import transaction
from django.db.models import Q
from django.utils.encoding import DjangoUnicodeDecodeError
from django.utils.http import urlsafe_base64_decode
from rest_framework import serializers

from momcare_platform.core.common.languages import SUPPORTED_LANGUAGES
from momcare_platform.core.common.mail import send_email_otp
from momcare_platform.core.common.rls import bypass_rls
from momcare_platform.core.common.time_zones import timezone_for_country
from momcare_platform.core.common.validators import ValidatedFieldsMixin, validate_password_shape
from momcare_platform.core.geo.addresses import AddressInputSerializer, StructuredAddressMixin
from momcare_platform.core.organization.models import Organization
from momcare_platform.core.users.models import Role, User


class RegisterSerializer(ValidatedFieldsMixin, StructuredAddressMixin, AddressInputSerializer):
    address_country_required = True
    field_rules = {
        "first_name": "person_name",
        "last_name": "person_name",
        "email": "email",
        "phone": "phone",
        "org_name": "org_name",
        "license_number": "registration_number",
        "org_email": "email",
        "org_phone": "phone",
        "address_line1": "address_line",
        "address_line2": "address_line",
        "city": "place",
        "state": "place",
        "postal_code": "postal_code",
    }

    # Step 1 — personal details
    first_name = serializers.CharField(max_length=60)
    last_name = serializers.CharField(max_length=60)
    email = serializers.EmailField(max_length=254)
    password = serializers.CharField(write_only=True, trim_whitespace=False)
    phone = serializers.CharField(max_length=20, required=False, allow_blank=True, default="")
    gender = serializers.ChoiceField(choices=User.GENDER_CHOICES, required=False, allow_blank=True, default="")

    # Step 2 — org identity
    org_name = serializers.CharField(max_length=200)
    # Evidence a platform admin checks before approving the application —
    # see Organization.license_number's own field comment. Required: an
    # application with nothing to verify against isn't one a reviewer can
    # actually act on.
    license_number = serializers.CharField(max_length=100)

    # Step 3 — org contact
    org_email = serializers.EmailField(max_length=254)
    org_phone = serializers.CharField(max_length=20)

    # Step 4 — org location
    address_line1 = serializers.CharField(max_length=200)
    address_line2 = serializers.CharField(max_length=200, required=False, allow_blank=True, default="")
    city = serializers.CharField(max_length=80)
    # Required, but a chosen province (admin1) fills it -- enforced by StructuredAddressMixin.
    state = serializers.CharField(max_length=80, required=False, allow_blank=True)
    postal_code = serializers.CharField(max_length=20)
    # country / country_code / admin1 / admin2 come from AddressInputSerializer.

    def validate_email(self, value):
        if User.objects.filter(email__iexact=value).exists():
            raise serializers.ValidationError("A user with this email already exists.")
        return value.lower()

    def validate_password(self, value):
        validate_password_shape(value)
        validate_password(value)
        return value

    def validate_phone(self, value):
        value = value.strip()
        if value and User.objects.filter(phone=value).exists():
            raise serializers.ValidationError("This phone number is already registered.")
        return value

    @transaction.atomic
    def create(self, validated_data):
        role = Role.objects.get(code=settings.ROLE_HOSPITAL_ADMIN)

        user = User.objects.create_user(
            email=validated_data["email"],
            password=validated_data["password"],
            first_name=validated_data["first_name"],
            last_name=validated_data["last_name"],
            phone=validated_data.get("phone") or None,
            gender=validated_data.get("gender", ""),
            role=role,
        )

        org = Organization.objects.create(
            name=validated_data["org_name"],
            license_number=validated_data["license_number"],
            owner=user,
            phone=validated_data["org_phone"],
            email=validated_data["org_email"],
            address_line1=validated_data["address_line1"],
            address_line2=validated_data.get("address_line2", ""),
            city=validated_data["city"],
            state=validated_data["state"],
            postal_code=validated_data["postal_code"],
            country=validated_data["country"],
            country_code=validated_data["country_code"],
            admin1=validated_data.get("admin1"),
            admin2=validated_data.get("admin2"),
            # Derived like the region: a one-zone country's zone, else the default for the admin to set.
            timezone=timezone_for_country(validated_data["country_code"]) or "UTC",
        )

        user.organization = org
        user.save(update_fields=["organization", "updated_at"])

        return user


class UserMeSerializer(serializers.ModelSerializer):
    role_code = serializers.CharField(read_only=True)
    organization_name = serializers.CharField(source="organization.name", read_only=True)
    # None for a platform_admin or a patient - neither has a Staff row. The
    # frontend needs this to know whether "me" matches a given care-team
    # row's staff id, e.g. to decide whether to show that pregnancy's write
    # controls without a second round-trip.
    staff_id = serializers.SerializerMethodField()
    # Phase 10A: which frontend this account belongs in, so one login screen
    # can route by role: "platform" (the console), "hospital" (the clinical
    # portal), "ngo" (the NGO portal) or "patient_app" (the mobile app).
    portal = serializers.SerializerMethodField()

    class Meta:
        model = User
        fields = [
            "id",
            "email",
            "first_name",
            "last_name",
            "phone",
            "gender",
            "role_code",
            "portal",
            "organization_id",
            "organization_name",
            "staff_id",
            "is_email_verified",
            # True until an invited staff member has chosen their own
            # password. The frontend uses this to send them straight to the
            # set-password screen instead of a half-usable portal.
            "requires_password_reset",
            "created_at",
        ]
        read_only_fields = fields

    def get_staff_id(self, obj):
        staff = getattr(obj, "staff", None)
        return str(staff.id) if staff else None

    def get_portal(self, obj) -> str:
        # Phase 16: every role mapped explicitly (core/users/portals.py); an
        # unmapped one raises -- login and /auth/me refuse such an account
        # before this runs, so it can never be routed to the wrong portal.
        from momcare_platform.core.users.portals import portal_for  # noqa: PLC0415

        return portal_for(obj)

    def to_representation(self, instance):
        data = super().to_representation(instance)
        # Only an NGO account (admin, coordinator and, from Phase 16, field
        # worker -- anyone with ``User.ngo``) gets its NGO's id and name (as only
        # a patient gets her patient ids): every other account's response is
        # unchanged but for ``portal``.
        if getattr(instance, "ngo_id", None):
            from momcare_platform.core.ngo.models import Ngo  # noqa: PLC0415

            # The account's own NGO only, read through the bypass: the login
            # response is built before any tenant variable is set.
            with bypass_rls():
                row = Ngo.objects.filter(pk=instance.ngo_id).values_list("name", "status").first()
            data["ngo_id"] = str(instance.ngo_id)
            data["ngo_name"] = row[0] if row else None
            data["ngo_badge"] = "Verified by MomCare" if row and row[1] == "verified" else None
        return data


class UserPreferencesSerializer(serializers.ModelSerializer):
    """PATCH /api/auth/me/: the preferences a user sets for themselves.

    Unknown keys are refused rather than ignored, so a client that tries to
    change a name or a role here learns at once that this is not the place.
    """

    language = serializers.ChoiceField(choices=[lang["code"] for lang in SUPPORTED_LANGUAGES])

    class Meta:
        model = User
        fields = ["language"]

    def validate(self, attrs):
        unknown = set(self.initial_data) - set(self.fields)
        if unknown:
            raise serializers.ValidationError(
                {key: "This field cannot be changed here." for key in sorted(unknown)},
            )
        return attrs


class PasswordChangeSerializer(serializers.Serializer):
    """Changing your own password, while signed in.

    The current password is required even though the request is authenticated.
    An access token proves the session was authenticated at some point, not that
    the person holding the laptop right now is its owner — an unlocked screen is
    enough to take an account over otherwise.
    """

    current_password = serializers.CharField(write_only=True, trim_whitespace=False)
    new_password = serializers.CharField(write_only=True, trim_whitespace=False)

    def validate_current_password(self, value):
        user = self.context["request"].user
        if not user.check_password(value):
            raise serializers.ValidationError("That is not your current password.")
        return value

    def validate_new_password(self, value):
        # Django's configured validators - length, commonness, similarity to the
        # user's own details. Run against the user so the similarity check has
        # something to compare with.
        validate_password_shape(value)
        validate_password(value, user=self.context["request"].user)
        return value

    def validate(self, attrs):
        if attrs["current_password"] == attrs["new_password"]:
            raise serializers.ValidationError(
                {"new_password": "The new password must be different from the current one."},
            )
        return attrs


def _resolve_reset_token_user(uid: str, token: str) -> User:
    """Shared by ResetPasswordSerializer and VerifyResetTokenSerializer — both
    need the same uid+token resolution, but only one of them also changes the
    password. Raises the same generic error either way: expired, tampered,
    and already-used all look identical from the outside, on purpose.
    """
    try:
        user_id = urlsafe_base64_decode(uid).decode()
        user = User.objects.get(pk=user_id)
    except TypeError, ValueError, OverflowError, User.DoesNotExist, DjangoUnicodeDecodeError:
        raise serializers.ValidationError(
            {"detail": "This reset link is not valid. Request a new one."},
        ) from None

    # An invitation link (72 h) is accepted only while the account has never
    # had a password chosen -- once it has, only the 1-hour reset token works.
    from momcare_platform.core.users.tokens import staff_invite_token_generator  # noqa: PLC0415

    valid = default_token_generator.check_token(user, token) or (
        user.requires_password_reset and staff_invite_token_generator.check_token(user, token)
    )
    if not valid:
        raise serializers.ValidationError(
            {"detail": "This reset link has expired or has already been used."},
        )
    return user


class ForgotPasswordSerializer(serializers.Serializer):
    """Asking for a reset link.

    Nothing here reveals whether the address is registered — see the view.
    """

    email = serializers.EmailField(max_length=254)


class VerifyResetTokenSerializer(serializers.Serializer):
    """Lets the frontend check a reset link is still good *before* showing the
    new-password form, instead of only finding out after the user fills it in
    and submits. Purely read-only — never changes anything. ResetPasswordView
    still re-validates the token itself regardless of what this said (the link
    could expire in the gap between the two calls), so this is a UX layer on
    top of that check, not a second source of truth.
    """

    uid = serializers.CharField()
    token = serializers.CharField()

    def validate(self, attrs):
        attrs["user"] = _resolve_reset_token_user(attrs["uid"], attrs["token"])
        return attrs


class ResetPasswordSerializer(serializers.Serializer):
    """Setting a new password from a link.

    ``uid`` and ``token`` come from the emailed URL. The token is Django's own
    reset token: signed rather than stored, derived from the user's current
    password hash and last login, so it stops working the moment it is used or
    the password changes by any other route. That is single-use without a table
    to keep, and without a token sitting in the database waiting to be stolen.
    """

    uid = serializers.CharField()
    token = serializers.CharField()
    new_password = serializers.CharField(write_only=True, trim_whitespace=False)

    def validate(self, attrs):
        user = _resolve_reset_token_user(attrs["uid"], attrs["token"])
        try:
            validate_password_shape(attrs["new_password"])
            validate_password(attrs["new_password"], user=user)
        except DjangoValidationError as exc:
            raise serializers.ValidationError({"new_password": list(exc.messages)}) from None
        attrs["user"] = user
        return attrs


# A family account a patient's invitation created and nobody ever used: no
# password was set (Django marks an unusable one with "!") and it never signed
# in. Patient sign-up may claim it (PatientRegisterSerializer.create).
_UNCLAIMED_FAMILY_ACCOUNT = Q(
    role__code=settings.ROLE_FAMILY_MEMBER, is_active=True, password__startswith="!", last_login__isnull=True
)


class PatientRegisterSerializer(ValidatedFieldsMixin, StructuredAddressMixin, AddressInputSerializer):
    """A woman creating her own account from the mobile app.

    She picks her own password here — unlike staff, there is no hospital to
    invite her, so there is nobody to send a link. Her account is created with
    **no organization**: she belongs to no hospital until one approves her
    join request, and until then there is no Patient row either.

    The account starts unverified (``is_email_verified=False``) and no
    tokens are issued from this endpoint — see ``PatientRegisterView``. An
    email OTP has to be confirmed before she can sign in at all.
    """

    address_country_required = True
    field_rules = {
        "email": "email",
        "first_name": "person_name",
        "last_name": "person_name",
        "phone": "phone",
        "address_line1": "address_line",
        "address_line2": "address_line",
        "city": "place",
        "state": "place",
        "postal_code": "postal_code",
    }

    email = serializers.EmailField(max_length=254)
    password = serializers.CharField(write_only=True, trim_whitespace=False)
    first_name = serializers.CharField(max_length=60)
    last_name = serializers.CharField(max_length=60)
    phone = serializers.CharField(max_length=20, required=False, allow_blank=True, default="")
    # Her address, given once here at registration and stored on her User. It
    # is copied onto her own Patient record when a hospital approves her.
    # Every address field is required.
    address_line1 = serializers.CharField(max_length=200)
    address_line2 = serializers.CharField(max_length=200)
    city = serializers.CharField(max_length=80)
    # Required, but a chosen province (admin1) fills it -- enforced by StructuredAddressMixin.
    state = serializers.CharField(max_length=80, required=False, allow_blank=True)
    postal_code = serializers.CharField(max_length=20)
    # country / country_code / admin1 / admin2 come from AddressInputSerializer.

    def validate_email(self, value):
        value = value.lower().strip()
        # Platform-wide, like staff onboarding: email is the global sign-in
        # identity, so a collision anywhere is what this exists to catch.
        # An unverified PATIENT row is the one exception — she may have
        # mistyped a field, lost the code, or let it expire, and a single
        # abandoned attempt must not permanently claim an email she never
        # actually got to use. create() below deletes that stale row before
        # making the fresh one.
        #
        # Every OTHER account — verified, or any non-patient role — blocks
        # the address for good. ``is_email_verified`` is never set for staff
        # or hospital owners at all (they're identity-checked a different
        # way), so without the role filter here a "retry" would try to
        # delete a real hospital admin's account to make room for a patient
        # signup — and 500 the moment that admin owns an Organization
        # (a protected FK), instead of failing as a clean validation error.
        with bypass_rls():
            blocked = (
                User.objects.filter(email__iexact=value)
                .exclude(role__code=settings.ROLE_PATIENT, is_email_verified=False)
                .exclude(_UNCLAIMED_FAMILY_ACCOUNT)
            )
            if blocked.exists():
                raise serializers.ValidationError("An account with this email already exists.")
        return value

    def validate_password(self, value):
        validate_password_shape(value)
        validate_password(value)
        return value

    def validate_phone(self, value):
        # User.phone is unique platform-wide; without this check a number
        # already held by any account reached the INSERT and came back as a
        # 500. An abandoned, unverified patient signup with the same email is
        # excluded: create() below deletes that row before inserting.
        value = value.strip()
        if not value:
            return value
        with bypass_rls():
            # The raw body: this runs even when the email field itself failed
            # (a number there was an AttributeError, a 500).
            raw_email = self.initial_data.get("email")
            own_email = raw_email.strip() if isinstance(raw_email, str) and "\x00" not in raw_email else ""
            taken = (
                User.objects.filter(phone=value)
                .exclude(email__iexact=own_email, role__code=settings.ROLE_PATIENT, is_email_verified=False)
                .exclude(Q(email__iexact=own_email) & _UNCLAIMED_FAMILY_ACCOUNT)
            )
            if taken.exists():
                raise serializers.ValidationError("This phone number is already registered.")
        return value

    @transaction.atomic
    def create(self, validated_data):
        from momcare_platform.core.users.models import AuthEvent, EmailVerificationCode

        with bypass_rls():
            # A family invitation made a passwordless account for this address
            # (and an earlier sign-up may have turned it into an unverified
            # patient). Invitations point at it (PROTECT), so it is never deleted:
            # it becomes her sign-up, and she accepts any invitation signed in.
            # Before, one invitation blocked the address from patient sign-up for good.
            reusable = (
                User.objects.filter(email__iexact=validated_data["email"])
                .filter(
                    _UNCLAIMED_FAMILY_ACCOUNT
                    | Q(
                        role__code=settings.ROLE_PATIENT, is_email_verified=False, family_grants_received__isnull=False
                    )
                )
                .first()
            )
            if reusable is not None:
                user = self._sign_up_on(reusable, validated_data)
                _, code = EmailVerificationCode.issue(user)
                self.email_outcome = send_email_otp(user, code)
                return user
            abandoned = list(
                User.objects.filter(
                    email__iexact=validated_data["email"],
                    role__code=settings.ROLE_PATIENT,
                    is_email_verified=False,
                ).values_list("pk", flat=True)
            )
            if abandoned:
                # A sign-in attempt on the abandoned signup wrote AuthEvent rows.
                # Their FK is SET_NULL, and the table's append-only trigger refuses
                # that UPDATE: the delete below came back as a 500 on every retry
                # for 90 days. DELETE is allowed (it is what pruning does).
                AuthEvent.objects.filter(user_id__in=abandoned).delete()
                User.objects.filter(pk__in=abandoned).delete()

            user = User.objects.create_user(
                email=validated_data["email"],
                password=validated_data["password"],
                first_name=validated_data["first_name"],
                last_name=validated_data["last_name"],
                phone=validated_data.get("phone") or None,
                role=Role.objects.get(code=settings.ROLE_PATIENT),
                address_line1=validated_data["address_line1"],
                address_line2=validated_data["address_line2"],
                city=validated_data["city"],
                state=validated_data["state"],
                postal_code=validated_data["postal_code"],
                country=validated_data["country"],
                country_code=validated_data["country_code"],
                admin1=validated_data.get("admin1"),
                admin2=validated_data.get("admin2"),
            )

        _, code = EmailVerificationCode.issue(user)
        # Kept for the view: the app can tell her the email did not leave.
        self.email_outcome = send_email_otp(user, code)
        return user

    @staticmethod
    def _sign_up_on(account, data):
        """Her sign-up on an existing unclaimed account (see create)."""
        account.role = Role.objects.get(code=settings.ROLE_PATIENT)
        account.set_password(data["password"])
        account.is_email_verified = False
        account.requires_password_reset = False
        account.phone = data.get("phone") or None
        for field in (
            "first_name",
            "last_name",
            "address_line1",
            "address_line2",
            "city",
            "state",
            "postal_code",
            "country",
            "country_code",
        ):
            setattr(account, field, data[field])
        account.admin1 = data.get("admin1")
        account.admin2 = data.get("admin2")
        account.save()
        return account
