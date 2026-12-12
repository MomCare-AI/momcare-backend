"""Routing for an ambulance's ETA (Phase 22, design N4 / X12).

A provider interface with an honest no-key default:

- ``straight_line`` (default): the great-circle distance
  (``outreach.services.distance_km``, haversine) times a road factor
  (``MOMCARE_ROUTING_ROAD_FACTOR``, 1.4), at an assumed average speed
  (``MOMCARE_ROUTING_DEFAULT_SPEED_KMH``, 30 km/h). **Both numbers are
  builder's calls, not measurements**: roads are rarely straight, and 30 km/h
  is a cautious average for an ambulance on mixed urban and rural Pakistani
  roads. Every answer says ``estimate: true`` and ``provider:
  "straight_line"``, so no client can show it as a real route.
- ``osrm``: a self-hosted Open Source Routing Machine (BSD-2, on OpenStreetMap
  data, ODbL) when ``MOMCARE_ROUTING_OSRM_URL`` is set. The public OSRM demo
  server is **not** for production use (its usage policy), so there is no
  default URL. A road route without live traffic: ``estimate: false`` means
  "routed on the road network", never "guaranteed". If the server fails, the
  straight line answers instead with ``fallback_reason:
  "provider_unavailable"`` (the nutrition providers' pattern): an ETA must
  never 500.

Nothing about her is sent to a routing server: only two coordinate pairs.
"""

from __future__ import annotations

import logging
import math
from dataclasses import asdict, dataclass

import httpx
from django.conf import settings

logger = logging.getLogger(__name__)

PROVIDER_STRAIGHT_LINE = "straight_line"
PROVIDER_OSRM = "osrm"
OSRM_TIMEOUT_SECONDS = 3.0


@dataclass(frozen=True)
class RouteEstimate:
    distance_km: float
    duration_seconds: int
    provider: str
    estimate: bool
    basis: str
    fallback_reason: str | None = None

    def as_dict(self) -> dict:
        return asdict(self)


def straight_line(from_lat, from_lng, to_lat, to_lng, *, fallback_reason: str | None = None) -> RouteEstimate:
    from momcare_platform.modules.pregnancy.outreach.services import distance_km  # noqa: PLC0415

    factor = float(settings.MOMCARE_ROUTING_ROAD_FACTOR)
    speed = float(settings.MOMCARE_ROUTING_DEFAULT_SPEED_KMH)
    road_km = distance_km(from_lat, from_lng, to_lat, to_lng) * factor
    return RouteEstimate(
        distance_km=round(road_km, 2),
        duration_seconds=round(road_km / speed * 3600),
        provider=PROVIDER_STRAIGHT_LINE,
        estimate=True,
        basis=(
            f"Straight-line distance x {factor:g} at an assumed {speed:g} km/h. An estimate, not a route: "
            "no routing service is configured."
        ),
        fallback_reason=fallback_reason,
    )


def osrm(from_lat, from_lng, to_lat, to_lng, *, base_url: str) -> RouteEstimate:
    """``GET {base}/route/v1/driving/{lng},{lat};{lng},{lat}?overview=false``
    (OSRM's HTTP API v1: lon,lat order). Raises on any failure."""
    url = (
        f"{base_url.rstrip('/')}/route/v1/driving/"
        f"{float(from_lng):.6f},{float(from_lat):.6f};{float(to_lng):.6f},{float(to_lat):.6f}"
    )
    response = httpx.get(url, params={"overview": "false"}, timeout=OSRM_TIMEOUT_SECONDS)
    response.raise_for_status()
    body = response.json()
    if not isinstance(body, dict) or body.get("code") != "Ok" or not body.get("routes"):
        raise ValueError("OSRM answered without a route")
    route = body["routes"][0]
    distance, duration = float(route["distance"]), float(route["duration"])
    if not (math.isfinite(distance) and math.isfinite(duration)) or distance < 0 or duration < 0:
        # "duration": Infinity made round() raise OverflowError (a 500 on the track).
        raise ValueError("OSRM answered an impossible route")
    return RouteEstimate(
        distance_km=round(distance / 1000, 2),
        duration_seconds=round(duration),
        provider=PROVIDER_OSRM,
        estimate=False,
        basis="Road route from the configured OSRM server (no live traffic).",
    )


def route(from_lat, from_lng, to_lat, to_lng) -> RouteEstimate:
    """The configured provider's answer, else the straight-line estimate."""
    base_url = (settings.MOMCARE_ROUTING_OSRM_URL or "").strip()
    if not base_url:
        return straight_line(from_lat, from_lng, to_lat, to_lng)
    try:
        return osrm(from_lat, from_lng, to_lat, to_lng, base_url=base_url)
    except (httpx.HTTPError, ValueError, KeyError, TypeError, IndexError, AttributeError, OverflowError) as exc:
        # The failure's kind only: never a coordinate (they locate her).
        logger.warning("Routing provider osrm unavailable: %s", type(exc).__name__)
        return straight_line(from_lat, from_lng, to_lat, to_lng, fallback_reason="provider_unavailable")


def configured_provider() -> str:
    return PROVIDER_OSRM if (settings.MOMCARE_ROUTING_OSRM_URL or "").strip() else PROVIDER_STRAIGHT_LINE
