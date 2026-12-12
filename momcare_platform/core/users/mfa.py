"""Two-factor sign-in with an authenticator app (Phase 9, TOTP, RFC 6238).

Who: platform admins (Phase 9) -- they can approve hospitals, suspend accounts
and see across every tenant, so a stolen password alone must not be enough --
and, since Phase 23 (design A6, opt-in), hospital and NGO administrators.
``ENROLMENT_ROLES`` is the list; clinicians, patients and field staff are not
offered it. Enforcement is per enrolled account for everyone; the
``MOMCARE_PLATFORM_ADMIN_MFA_REQUIRED`` switch concerns platform admins only.

How it works:

1. **Enrol** -- ``start_enrolment`` makes a fresh secret and returns it with an
   ``otpauth://`` provisioning URI (the QR code an authenticator app scans).
   Nothing changes for sign-in until ``confirm_enrolment`` receives a valid
   code from the app, which proves the app has the secret. Confirming returns
   ten single-use recovery codes, shown once.
2. **Sign in** -- once confirmed, ``/api/auth/login/`` stops issuing tokens
   after the password: it returns ``mfa_required`` and a short-lived signed
   ``mfa_token``. ``/api/auth/mfa/verify/`` exchanges that token plus a code
   (or a recovery code) for the usual tokens; the new session is marked
   ``mfa_verified``.
3. **Enforce** -- per account once enrolled (the login step-up above), and,
   when ``MOMCARE_PLATFORM_ADMIN_MFA_REQUIRED`` is on, for every platform
   admin before any console endpoint answers (``IsPlatformAdmin``). The
   setting is off in production by default so the live demo's platform admin,
   who has no authenticator yet, is not locked out by a deploy.

Every code is accepted once: ``last_used_step`` records the 30-second step of
the last code used, and a code from that step or earlier is refused (RFC 6238
section 5.2). One step of clock drift either side is allowed.

The tables are platform-only under RLS, so every function here works inside
``bypass_rls()``.
"""

from __future__ import annotations

import hashlib
import hmac
import secrets
import time
import uuid

import pyotp
from django.conf import settings
from django.core import signing
from django.core.cache import cache
from django.db import transaction
from django.utils import timezone

from momcare_platform.core.common.rls import bypass_rls
from momcare_platform.core.users.models import MFARecoveryCode, TOTPDevice

PERIOD_SECONDS = 30
DIGITS = 6
# Steps either side of "now" still accepted, for a phone clock a little off.
DRIFT_STEPS = 1
RECOVERY_CODE_COUNT = 10

# Phase 23: the roles that may enrol (opt-in for the two tenant administrators).
ENROLMENT_ROLES = frozenset({settings.ROLE_PLATFORM_ADMIN, settings.ROLE_HOSPITAL_ADMIN, settings.ROLE_NGO_ADMIN})

_LOGIN_SALT = "momcare.mfa-login"
_USED_TOKEN_KEY = "mfa-login-used:{}"


class MFAError(Exception):
    """A refused two-factor step; the message is safe to show."""

    def __init__(self, message: str, code: str):
        super().__init__(message)
        self.code = code


# ── RFC 6238 ─────────────────────────────────────────────────────────────────


def code_at(secret: str, for_time: float, *, digits: int = DIGITS) -> str:
    """The code for ``secret`` at a Unix time (pyotp; checked against the RFC
    6238 appendix B vectors in the tests)."""
    return pyotp.TOTP(secret, digits=digits, interval=PERIOD_SECONDS).at(int(for_time))


def _step(for_time: float) -> int:
    return int(for_time) // PERIOD_SECONDS


def matching_step(secret: str, code: str, *, now: float | None = None) -> int | None:
    """The time step ``code`` is valid for (now, or one step either side), else None.
    Compared in constant time."""
    code = (code or "").strip().replace(" ", "")
    if len(code) != DIGITS or not (code.isascii() and code.isdigit()):
        # "²²²²²²" is digits to str.isdigit(); compare_digest then raised TypeError (500).
        return None
    now = time.time() if now is None else now
    totp = pyotp.TOTP(secret, digits=DIGITS, interval=PERIOD_SECONDS)
    current = _step(now)
    for step in range(current - DRIFT_STEPS, current + DRIFT_STEPS + 1):
        if hmac.compare_digest(totp.generate_otp(step), code):
            return step
    return None


def provisioning_uri(secret: str, account: str) -> str:
    return pyotp.TOTP(secret, digits=DIGITS, interval=PERIOD_SECONDS).provisioning_uri(
        name=account, issuer_name=settings.MOMCARE_MFA_ISSUER
    )


# ── Enrolment ────────────────────────────────────────────────────────────────


def device_for(user) -> TOTPDevice | None:
    with bypass_rls():
        return TOTPDevice.objects.filter(user=user).first()


def is_enrolled(user) -> bool:
    """True once a confirmed authenticator exists: from then on every sign-in needs a code."""
    if user is None or not getattr(user, "pk", None):
        return False
    with bypass_rls():
        return TOTPDevice.objects.filter(user=user, confirmed_at__isnull=False).exists()


def recovery_codes_remaining(user) -> int:
    with bypass_rls():
        return MFARecoveryCode.objects.filter(user=user, used_at__isnull=True).count()


def start_enrolment(user) -> dict:
    """A fresh secret (replacing any unconfirmed one). Refused once confirmed:
    turning it off first is a deliberate, separately authenticated step."""
    with bypass_rls(), transaction.atomic():
        device = TOTPDevice.objects.select_for_update().filter(user=user).first()
        if device is not None and device.is_confirmed:
            raise MFAError("Two-factor sign-in is already on for this account.", "mfa_already_enabled")
        secret = pyotp.random_base32(length=32)
        if device is None:
            device = TOTPDevice.objects.create(user=user, secret=secret)
        else:
            device.secret = secret
            device.last_used_step = None
            device.save(update_fields=["secret", "last_used_step"])
    return {
        "secret": secret,
        "provisioning_uri": provisioning_uri(secret, user.email),
        "issuer": settings.MOMCARE_MFA_ISSUER,
        "account_name": user.email,
        "digits": DIGITS,
        "period": PERIOD_SECONDS,
        "algorithm": "SHA1",
    }


def _hash_recovery(code: str) -> str:
    normalised = code.strip().lower().replace("-", "").replace(" ", "")
    return hashlib.sha256(normalised.encode()).hexdigest()


def _new_recovery_codes(user) -> list[str]:
    """Replace every recovery code of ``user``; return the new plaintext ones (shown once)."""
    MFARecoveryCode.objects.filter(user=user).delete()
    codes = []
    for _ in range(RECOVERY_CODE_COUNT):
        raw = secrets.token_hex(8)  # 64 random bits
        codes.append("-".join(raw[i : i + 4] for i in range(0, 16, 4)))
    MFARecoveryCode.objects.bulk_create([MFARecoveryCode(user=user, code_hash=_hash_recovery(c)) for c in codes])
    return codes


def _accept_code(device: TOTPDevice, code: str) -> bool:
    """Check a code against a locked device row and, if valid, burn its step."""
    step = matching_step(device.secret, code)
    if step is None:
        return False
    if device.last_used_step is not None and step <= device.last_used_step:
        return False  # replayed, or older than a code already used
    device.last_used_step = step
    device.save(update_fields=["last_used_step"])
    return True


def confirm_enrolment(user, code: str) -> list[str]:
    """The app's first code turns two-factor on. Returns the recovery codes."""
    with bypass_rls(), transaction.atomic():
        device = TOTPDevice.objects.select_for_update().filter(user=user).first()
        if device is None:
            raise MFAError("Start the setup first.", "mfa_not_started")
        if device.is_confirmed:
            raise MFAError("Two-factor sign-in is already on for this account.", "mfa_already_enabled")
        if not _accept_code(device, code):
            raise MFAError("That code is not valid. Check the time on your phone and try again.", "invalid_code")
        device.confirmed_at = timezone.now()
        device.save(update_fields=["confirmed_at"])
        return _new_recovery_codes(user)


def verify_code(user, *, code: str = "", recovery_code: str = "") -> str | None:
    """Check a second factor for ``user``. Returns ``"totp"`` or
    ``"recovery_code"`` for the method that passed, else None. A used recovery
    code is spent; a used TOTP step cannot be reused."""
    with bypass_rls(), transaction.atomic():
        device = TOTPDevice.objects.select_for_update().filter(user=user, confirmed_at__isnull=False).first()
        if device is None:
            return None
        if code and _accept_code(device, code):
            return "totp"
        if recovery_code:
            spent = MFARecoveryCode.objects.filter(
                user=user, code_hash=_hash_recovery(recovery_code), used_at__isnull=True
            ).update(used_at=timezone.now())
            if spent:
                return "recovery_code"
    return None


def regenerate_recovery_codes(user, code: str) -> list[str]:
    if verify_code(user, code=code) != "totp":
        raise MFAError("That code is not valid.", "invalid_code")
    with bypass_rls(), transaction.atomic():
        return _new_recovery_codes(user)


def disable(user) -> None:
    with bypass_rls(), transaction.atomic():
        MFARecoveryCode.objects.filter(user=user).delete()
        TOTPDevice.objects.filter(user=user).delete()


# ── The sign-in step-up token ────────────────────────────────────────────────


def issue_login_token(user, client_type: str) -> str:
    """Proof that the password step passed, valid ``MOMCARE_MFA_LOGIN_TOKEN_SECONDS``.
    Signed (so it cannot be forged or pointed at another account) and single
    use (its nonce is remembered once spent). Carries the client type so a web
    password step cannot finish as a 30-day mobile session."""
    return signing.dumps({"u": str(user.pk), "n": uuid.uuid4().hex, "c": client_type}, salt=_LOGIN_SALT)


def read_login_token(token: str) -> dict | None:
    try:
        payload = signing.loads(token or "", salt=_LOGIN_SALT, max_age=settings.MOMCARE_MFA_LOGIN_TOKEN_SECONDS)
    except signing.BadSignature:  # SignatureExpired is a subclass
        return None
    if not isinstance(payload, dict) or not payload.get("u") or not payload.get("n"):
        return None
    if cache.get(_USED_TOKEN_KEY.format(payload["n"])):
        return None
    return payload


def spend_login_token(payload: dict) -> bool:
    """Spend the token once: ``cache.add`` is atomic, so of two parallel
    verifies (TOTP and a recovery code) only one finishes the sign-in."""
    return bool(cache.add(_USED_TOKEN_KEY.format(payload["n"]), True, settings.MOMCARE_MFA_LOGIN_TOKEN_SECONDS + 60))
