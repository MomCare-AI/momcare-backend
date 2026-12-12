"""Rate limits on the endpoints that accept a credential or create an account.

``auth_sensitive`` was named on several views for months but never enforced:
DRF only honours ``throttle_scope`` when ``ScopedRateThrottle`` is among the
view's throttle classes, and it was not. ``AUTH_THROTTLES`` is the list those
views now declare explicitly, so the limit is visible where it applies.

Two kinds of limit:

- per client IP (``ScopedRateThrottle``): stops one machine hammering the
  endpoint. Keyed on the address DRF trusts after ``NUM_PROXIES``.
- per email address on login (``LoginFailureLimiter``): stops a distributed
  guess at one account, which an IP limit cannot see. It counts **failed**
  attempts only, so a hospital whose staff all sign in from one NAT address at
  8 a.m. is not locked out by its own successful logins, and the owner of an
  account can still get in once the window passes.

Counters live in the default cache (the database cache in production, shared by
every worker). ``conftest.py`` clears the cache between tests.
"""

from __future__ import annotations

import hashlib
import time

from django.conf import settings
from django.core.cache import cache
from django.db import connection
from rest_framework.throttling import AnonRateThrottle, ScopedRateThrottle, UserRateThrottle

#: Throttle classes for every credential / account-creating endpoint.
AUTH_THROTTLES = [ScopedRateThrottle, AnonRateThrottle, UserRateThrottle]

#: Throttle classes for the token refresh endpoint: its own scope only. The
#: default anonymous allowance (100 a day per address) is deliberately left
#: out -- the web app refreshes on every page load, so a hospital's staff
#: sharing one address used it up in a morning and were locked out for hours.
REFRESH_THROTTLES = [ScopedRateThrottle]

#: Throttle classes for signing in (login, the MFA code): its own per-address
#: scope, without the default anonymous allowance -- 100 sign-ins a day per
#: address locked a hospital behind one NAT address out until the next day,
#: the failure REFRESH_THROTTLES fixed for refresh. The per-email failure limit
#: below is what stops guessing at one account.
LOGIN_THROTTLES = [ScopedRateThrottle]


class LoginFailureLimiter:
    """At most ``LOGIN_FAILURE_LIMIT`` failed logins per email per
    ``LOGIN_FAILURE_WINDOW_SECONDS``. The email is hashed in the cache key so
    the cache never holds a list of addresses people tried."""

    prefix = "login-fail:"

    @staticmethod
    def _key(email: str) -> str:
        digest = hashlib.sha256(email.strip().lower().encode()).hexdigest()
        return f"{LoginFailureLimiter.prefix}{digest}"

    @classmethod
    def _recent(cls, email: str) -> list[float]:
        window = settings.LOGIN_FAILURE_WINDOW_SECONDS
        now = time.time()
        return [t for t in cache.get(cls._key(email), []) if now - t < window]

    @classmethod
    def serialize(cls, email: str) -> None:
        """Sign-ins for one address wait for each other until the request
        commits. ``record_failure`` is a cache read-then-write (and the
        database cache's writes are only seen after commit): parallel wrong
        guesses each read the same list and counted as one, so the limit of
        LOGIN_FAILURE_LIMIT became that many waves of guesses."""
        if not connection.in_atomic_block:
            return
        key = int.from_bytes(
            hashlib.sha256(b"login-fail:" + email.strip().lower().encode()).digest()[:8], "big", signed=True
        )
        with connection.cursor() as cursor:
            cursor.execute("SELECT pg_advisory_xact_lock(%s)", [key])

    @classmethod
    def is_locked(cls, email: str) -> bool:
        return len(cls._recent(email)) >= settings.LOGIN_FAILURE_LIMIT

    @classmethod
    def retry_after(cls, email: str) -> int:
        recent = cls._recent(email)
        if not recent:
            return 0
        return max(1, int(settings.LOGIN_FAILURE_WINDOW_SECONDS - (time.time() - min(recent))))

    @classmethod
    def record_failure(cls, email: str) -> None:
        recent = cls._recent(email)
        recent.append(time.time())
        cache.set(cls._key(email), recent, settings.LOGIN_FAILURE_WINDOW_SECONDS)

    @classmethod
    def reset(cls, email: str) -> None:
        cache.delete(cls._key(email))
