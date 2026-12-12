"""Thin OpenRouter wrapper -- the only place this project makes an outbound
HTTP call to a third-party AI provider.

Best-effort, matching core.common.mail's existing convention: every function
here logs and returns None on any failure rather than raising. A clinician
seeing yesterday's cached AISummary beats seeing an error page.
"""

from __future__ import annotations

import base64
import logging
import time
from typing import NamedTuple

import httpx
from django.conf import settings
from django.core.cache import cache
from django.utils import timezone

logger = logging.getLogger(__name__)

_BASE_URL = "https://openrouter.ai/api/v1"
_WEB_MAX_RESULTS = 5
_CATALOG_CACHE_KEY = "ai.openrouter_client.last_known_catalog"
# The outcome of the most recent real call, read by the health check. Kept in
# the shared cache (the database cache in production), so a call made by the
# ai-sweeps cron or a worker is visible to the web service too.
LAST_CALL_CACHE_KEY = "ai.openrouter_client.last_call"


def _record_outcome(*, ok: bool, model: str, status_code: int | None = None) -> None:
    """Remember whether the latest call worked. Never raises: a cache hiccup
    must not turn a good AI answer into a failure."""
    try:
        cache.set(
            LAST_CALL_CACHE_KEY,
            {"ok": ok, "model": model, "status_code": status_code, "at": timezone.now().isoformat()},
            timeout=None,
        )
    except Exception:  # noqa: BLE001 - best-effort bookkeeping only
        logger.warning("Could not record the OpenRouter call outcome in the cache", exc_info=True)


def _status_code_of(exc: Exception) -> int | None:
    if isinstance(exc, httpx.HTTPStatusError):
        return exc.response.status_code
    return None


def _elapsed_ms(started: float) -> int:
    return int((time.monotonic() - started) * 1000)


def _usage_of(response) -> dict | None:
    """The provider's ``usage`` object (token counts and, with usage
    accounting, ``cost``) -- numbers only; never the text."""
    try:
        usage = response.json().get("usage")
    except Exception:  # noqa: BLE001
        return None
    return usage if isinstance(usage, dict) else None


def _note(model: str, *, ok: bool, status_code: int | None, response, started: float, web_search: bool = False):
    """One HTTP attempt for the usage record (Phase 16, ``core/ai/usage.py``):
    numbers only -- never the prompt, the image or the answer."""
    from momcare_platform.core.ai.usage import note_call  # noqa: PLC0415

    if status_code is None and response is not None:
        status_code = getattr(response, "status_code", None)
    note_call(
        model=model,
        ok=ok,
        status_code=status_code,
        usage=_usage_of(response) if response is not None else None,
        latency_ms=_elapsed_ms(started),
        web_search=web_search,
    )


# Asks OpenRouter to report what the call cost (its "usage accounting"); the
# answer's ``usage`` object then carries ``cost`` beside the token counts.
# Recorded as reported, never estimated (null when absent).
USAGE_ACCOUNTING = {"include": True}


def last_call_outcome() -> dict | None:
    """The outcome of the most recent OpenRouter call, or None if none is on record."""
    try:
        return cache.get(LAST_CALL_CACHE_KEY)
    except Exception:  # noqa: BLE001
        return None


def generate(prompt: str, *, model: str, max_tokens: int, timeout: float = 10.0) -> str | None:
    """One chat-completion call. `model` is always passed in explicitly by
    the caller (read from AIProviderConfig) -- this function has zero
    model-specific branching, which is what makes switching models a
    zero-logic-change operation. ``timeout`` defaults to the short value the
    one-paragraph summary needs; a caller asking for a much longer answer (the
    care-plan generator) passes its own."""
    if not settings.OPENROUTER_API_KEY:
        logger.warning("OPENROUTER_API_KEY is not set -- skipping generate() call")
        return None
    started, response = time.monotonic(), None
    try:
        response = httpx.post(
            f"{_BASE_URL}/chat/completions",
            headers={"Authorization": f"Bearer {settings.OPENROUTER_API_KEY}"},
            json={
                "model": model,
                "max_tokens": max_tokens,
                "messages": [{"role": "user", "content": prompt}],
                "usage": USAGE_ACCOUNTING,
            },
            # Kept short (matching list_available_models()'s own timeout) --
            # no lock or transaction is held during this call (see
            # generate_patient_summary()), but a 2-worker gunicorn still ties
            # up one whole worker for as long as this runs.
            timeout=timeout,
        )
        response.raise_for_status()
        content = response.json()["choices"][0]["message"]["content"]
    except Exception as exc:
        logger.exception("OpenRouter generate() call failed (model=%s)", model)
        _record_outcome(ok=False, model=model, status_code=_status_code_of(exc))
        _note(model, ok=False, status_code=_status_code_of(exc), response=response, started=started)
        return None
    _record_outcome(ok=True, model=model, status_code=200)
    _note(model, ok=True, status_code=200, response=response, started=started)
    # A list of parts or null is no usable text (``.strip()`` on it 500'd the
    # template console); generate_with_image already checks the same.
    return content if isinstance(content, str) else None


def generate_with_image(
    prompt: str,
    image_bytes: bytes,
    *,
    mime_type: str,
    model: str,
    max_tokens: int,
    timeout: float = 30.0,
) -> str | None:
    """One chat-completion call with one image (Phase 14 meal photos).

    The body is exactly the fixed prompt, the image as a ``data:`` URL and a
    JSON-object response format: no ``user`` field, no metadata, nothing that
    names whose image it is (tested). Best-effort like ``generate``: logs and
    returns None on any failure, never the image or the answer in the log."""
    if not settings.OPENROUTER_API_KEY:
        logger.warning("OPENROUTER_API_KEY is not set -- skipping generate_with_image() call")
        return None
    data_url = f"data:{mime_type};base64,{base64.b64encode(image_bytes).decode('ascii')}"
    started, response = time.monotonic(), None
    try:
        response = httpx.post(
            f"{_BASE_URL}/chat/completions",
            headers={"Authorization": f"Bearer {settings.OPENROUTER_API_KEY}"},
            json={
                "model": model,
                "max_tokens": max_tokens,
                "temperature": 0,
                "response_format": {"type": "json_object"},
                "usage": USAGE_ACCOUNTING,
                "messages": [
                    {
                        "role": "user",
                        "content": [
                            {"type": "text", "text": prompt},
                            {"type": "image_url", "image_url": {"url": data_url}},
                        ],
                    }
                ],
            },
            timeout=timeout,
        )
        response.raise_for_status()
        content = response.json()["choices"][0]["message"]["content"]
    except Exception as exc:
        # The exception type only: an httpx error's text can carry the request
        # (and so the image).
        logger.warning("OpenRouter generate_with_image() call failed (model=%s, %s)", model, type(exc).__name__)
        _record_outcome(ok=False, model=model, status_code=_status_code_of(exc))
        _note(model, ok=False, status_code=_status_code_of(exc), response=response, started=started)
        return None
    _record_outcome(ok=True, model=model, status_code=200)
    _note(model, ok=True, status_code=200, response=response, started=started)
    return content if isinstance(content, str) else None


class Researched(NamedTuple):
    """An answer plus the web pages the model actually read to write it."""

    text: str
    citations: list[dict]  # [{"title": str, "url": str}], in the order OpenRouter returned them


def generate_researched(
    prompt: str, *, model: str, max_tokens: int, timeout: float = 45.0, web_search: bool = True
) -> Researched | None:
    """Like ``generate`` but with OpenRouter's live web search switched on: the model
    searches the web *for this request* and OpenRouter returns the pages it used as
    ``url_citation`` annotations. The links come from the search, never from the
    model's own words, so they can be opened and checked. ``web_search=False`` is the
    plain call (no citations) used when the search itself is unavailable.

    Best-effort like every function here: logs and returns None on any failure."""
    if not settings.OPENROUTER_API_KEY:
        logger.warning("OPENROUTER_API_KEY is not set -- skipping generate_researched() call")
        return None
    body: dict = {
        "model": model,
        "max_tokens": max_tokens,
        "messages": [{"role": "user", "content": prompt}],
        "usage": USAGE_ACCOUNTING,
    }
    if web_search:
        body["plugins"] = [{"id": "web", "max_results": _WEB_MAX_RESULTS}]
    started, response = time.monotonic(), None
    try:
        response = httpx.post(
            f"{_BASE_URL}/chat/completions",
            headers={"Authorization": f"Bearer {settings.OPENROUTER_API_KEY}"},
            json=body,
            timeout=timeout,
        )
        response.raise_for_status()
        message = response.json()["choices"][0]["message"]
        citations = []
        for annotation in message.get("annotations") or []:
            cite = annotation.get("url_citation") if isinstance(annotation, dict) else None
            if isinstance(cite, dict) and cite.get("url"):
                citations.append({"title": str(cite.get("title") or ""), "url": str(cite["url"])})
        result = Researched(message["content"], citations)
    except Exception as exc:
        logger.exception("OpenRouter generate_researched() call failed (model=%s, web_search=%s)", model, web_search)
        _record_outcome(ok=False, model=model, status_code=_status_code_of(exc))
        _note(
            model,
            ok=False,
            status_code=_status_code_of(exc),
            response=response,
            started=started,
            web_search=web_search,
        )
        return None
    _record_outcome(ok=True, model=model, status_code=200)
    _note(model, ok=True, status_code=200, response=response, started=started, web_search=web_search)
    return result


def list_available_models() -> list[dict] | None:
    """The live model catalog -- used to validate AIProviderConfig.current_model
    on write (see core.platform_admin's config endpoint) and to power the
    platform-admin picker UI. Always fetched fresh, never served from cache
    on a successful call -- the whole point is catching a model that stopped
    being served. Only on failure does it fall back to whatever catalog was
    last fetched successfully (design doc: 'falls back to whatever was
    fetched most recently rather than blocking the page'), rather than
    treating a brief OpenRouter outage as an outright empty catalog.
    """
    try:
        response = httpx.get(f"{_BASE_URL}/models", timeout=10.0)
        response.raise_for_status()
        catalog = [
            {"id": m["id"], "pricing": m.get("pricing"), "context_length": m.get("context_length")}
            for m in response.json()["data"]
        ]
        cache.set(_CATALOG_CACHE_KEY, catalog, timeout=None)
        return catalog
    except Exception:
        logger.exception("OpenRouter list_available_models() call failed")
        return cache.get(_CATALOG_CACHE_KEY)
