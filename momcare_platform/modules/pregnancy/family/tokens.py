"""The one-time link a family member follows to accept her invitation
(Phase 19, design P4): its own token type, like a staff invitation.

Derived from the grant itself -- its id, status, invitation time and account
-- with Django's signed-token machinery and its own ``key_salt``, so:

- it is single use: accepting turns the grant ``active`` and the token stops
  matching;
- re-sending the invitation moves ``invited_at``, so an older link dies;
- revoking it (status ``revoked``) kills it too;
- it lives ``MOMCARE_FAMILY_INVITE_HOURS`` (72), the lifetime the email states;
- it can never be replayed as a password-reset or staff-invitation token, or
  the other way round (different salt, different hash value).

Nothing is stored: no token sits in the database waiting to be stolen.
"""

from __future__ import annotations

from django.conf import settings
from django.contrib.auth.tokens import PasswordResetTokenGenerator
from django.utils.crypto import constant_time_compare
from django.utils.http import base36_to_int


class FamilyInviteTokenGenerator(PasswordResetTokenGenerator):
    key_salt = "momcare.family.tokens.FamilyInviteTokenGenerator"

    def _make_hash_value(self, grant, timestamp):
        return f"{grant.pk}{grant.status}{grant.invited_at.timestamp()}{grant.family_user_id}{timestamp}"

    def check_token(self, grant, token):
        if not (grant and token):
            return False
        try:
            ts_b36, _ = str(token).split("-")
            ts = base36_to_int(ts_b36)
        except ValueError:
            return False
        for secret in [self.secret, *self.secret_fallbacks]:
            if constant_time_compare(self._make_token_with_timestamp(grant, ts, secret), token):
                break
        else:
            return False
        return (self._num_seconds(self._now()) - ts) <= settings.MOMCARE_FAMILY_INVITE_HOURS * 3600


family_invite_token_generator = FamilyInviteTokenGenerator()


def make_token(grant) -> str:
    """The token for ``grant`` (the parent class is typed for users; the hash
    value above is the grant's own)."""
    return family_invite_token_generator.make_token(grant)
