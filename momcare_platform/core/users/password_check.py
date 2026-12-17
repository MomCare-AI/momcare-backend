"""Checking a signed-in person's own password (review batch 49).

Changing the password and switching two-factor sign-in on or off ask for it.
Those checks counted against nothing but the 10-a-minute request limit, so a
stolen session could guess about 14,400 passwords a day where sign-in allows
five per 15 minutes. They now share sign-in's per-account failure count (and
its lockout), and a wrong one is a ``login_failed`` security event.
"""

from __future__ import annotations

from rest_framework import status
from rest_framework.response import Response

from momcare_platform.core.common.throttling import LoginFailureLimiter
from momcare_platform.core.users import auth_events
from momcare_platform.core.users.models import AuthEvent

WRONG_PASSWORD = "wrong"
LOCKED = "locked"
OK = "ok"


def check_own_password(request, password) -> str:
    user = request.user
    email = user.email
    LoginFailureLimiter.serialize(email)
    if LoginFailureLimiter.is_locked(email):
        auth_events.record(AuthEvent.KIND_LOGIN_LOCKED_OUT, request=request, user=user, reason="password_check")
        return LOCKED
    if not isinstance(password, str) or not password or not user.check_password(password):
        LoginFailureLimiter.record_failure(email)
        auth_events.record(AuthEvent.KIND_LOGIN_FAILED, request=request, user=user, reason="password_check")
        return WRONG_PASSWORD
    return OK


def locked_response(request) -> Response:
    wait = LoginFailureLimiter.retry_after(request.user.email)
    return Response(
        {
            "detail": f"Too many wrong passwords for this account. Try again in {wait} seconds.",
            "code": "too_many_attempts",
            "retry_after": wait,
        },
        status=status.HTTP_429_TOO_MANY_REQUESTS,
        headers={"Retry-After": str(wait)},
    )
