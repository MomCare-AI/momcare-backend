"""The one-time link a newly invited staff member follows to choose a password.

Its own token generator, not the password-reset one, for one reason: lifetime.
Django's reset tokens all share ``PASSWORD_RESET_TIMEOUT`` (one hour here, on
purpose -- a reset link sitting in an inbox is a credential), but an invitation
is often opened the next day, and the email promised "a few days" while the
link died after an hour. ``STAFF_INVITE_TIMEOUT`` (72 hours) is the number the
email now quotes.

Everything else is inherited: the token is still derived from the password
hash and last login, so it stops working the moment a password is set by any
route, and a different ``key_salt`` means an invitation token can never be
replayed as a reset token or the other way round.
"""

from __future__ import annotations

from django.conf import settings
from django.contrib.auth.tokens import PasswordResetTokenGenerator
from django.utils.crypto import constant_time_compare
from django.utils.http import base36_to_int


class StaffInviteTokenGenerator(PasswordResetTokenGenerator):
    key_salt = "momcare.users.tokens.StaffInviteTokenGenerator"

    def check_token(self, user, token):
        """Django's own check, with the invitation's timeout instead of
        ``PASSWORD_RESET_TIMEOUT`` (which the parent reads from settings)."""
        if not (user and token):
            return False
        try:
            ts_b36, _ = token.split("-")
            ts = base36_to_int(ts_b36)
        except ValueError:
            return False
        for secret in [self.secret, *self.secret_fallbacks]:
            if constant_time_compare(self._make_token_with_timestamp(user, ts, secret), token):
                break
        else:
            return False
        return (self._num_seconds(self._now()) - ts) <= settings.STAFF_INVITE_TIMEOUT


staff_invite_token_generator = StaffInviteTokenGenerator()


def invite_lifetime_hours() -> int:
    return settings.STAFF_INVITE_TIMEOUT // 3600
