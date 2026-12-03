"""Video rooms for teleconsult appointments (Phase 19, design C10 / X12).

A provider interface with an honest no-key default:

- ``jitsi`` (default): a random room name on ``MOMCARE_VIDEO_JITSI_BASE_URL``
  (``https://meet.jit.si``). **Limits, stated in every join response:** the
  public meet.jit.si is a third-party server; anyone holding the link can
  join; calls are not end-to-end encrypted by default; since 2023 the public
  service asks the meeting's first participant to sign in and limits embedding
  it in other apps (re-check its current terms). Fine for demos. Before real
  use, point the base URL at a self-hosted Jitsi (Apache 2.0) or a contracted
  provider -- a configuration change, no code.
- ``none``: no link; the clinician phones her at the appointment time.

The room name is 32 hex characters from ``secrets`` (128 bits): no name, id or
date in it, so the link says nothing about who is in the call and cannot be
guessed. Nothing is recorded; there is no chat (messaging stays one-way,
Phase 8). A provider that needs a key (JaaS, a contracted service) is a new
class here, registered by name.
"""

from __future__ import annotations

import secrets
from dataclasses import dataclass

from django.conf import settings

JITSI_LIMITS = (
    "Demo video service: the public meet.jit.si server is run by a third party, anyone who has this link can "
    "join, calls are not end-to-end encrypted by default, and the first person to join may be asked to sign in. "
    "Do not share the link. Before real clinical use MomCare must point video at a self-hosted or contracted "
    "service."
)
NONE_LIMITS = "No video service is configured: your clinician will phone you at the appointment time."
SELF_HOSTED_NOTE = "Video runs on the server your hospital's MomCare configuration names. Do not share the link."


@dataclass(frozen=True)
class JoinInfo:
    provider: str
    join_url: str | None
    instructions: str
    limits: str
    # True while the public demo server is in use (the response says so).
    demo_service: bool


class JitsiProvider:
    name = "jitsi"

    def __init__(self, base_url: str):
        self.base_url = base_url.rstrip("/")

    def new_room(self) -> str:
        return secrets.token_hex(16)

    def join(self, room: str) -> JoinInfo:
        public = "meet.jit.si" in self.base_url
        return JoinInfo(
            provider=self.name,
            join_url=f"{self.base_url}/{room}" if room else None,
            instructions="Open the link at your appointment time; allow the camera and microphone.",
            limits=JITSI_LIMITS if public else SELF_HOSTED_NOTE,
            demo_service=public,
        )


class NoVideoProvider:
    name = "none"

    def new_room(self) -> str:
        return ""

    def join(self, room: str) -> JoinInfo:
        return JoinInfo(
            provider=self.name,
            join_url=None,
            instructions="Keep your phone with you: your clinician will call you at the appointment time.",
            limits=NONE_LIMITS,
            demo_service=False,
        )


def provider():
    """The configured provider (``MOMCARE_VIDEO_PROVIDER``)."""
    name = (getattr(settings, "MOMCARE_VIDEO_PROVIDER", "jitsi") or "jitsi").strip().lower()
    if name == "none":
        return NoVideoProvider()
    if name == "jitsi":
        return JitsiProvider(settings.MOMCARE_VIDEO_JITSI_BASE_URL)
    raise ValueError(f"Unknown MOMCARE_VIDEO_PROVIDER: {name!r} (jitsi | none)")


def provider_named(name: str):
    """The provider an appointment was booked with (its room belongs to it)."""
    if name == "none":
        return NoVideoProvider()
    return JitsiProvider(settings.MOMCARE_VIDEO_JITSI_BASE_URL)


def terms_versions() -> list[str]:
    return list(getattr(settings, "MOMCARE_VIDEO_TERMS_VERSIONS", []) or [])


def current_terms_version() -> str:
    versions = terms_versions()
    return versions[-1] if versions else ""
