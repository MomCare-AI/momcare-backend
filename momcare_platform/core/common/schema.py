"""OpenAPI schema generation (drf-spectacular), Phase 13.

Most endpoints here are plain ``APIView`` classes that build their payloads by
hand (field by field, on purpose: what leaves the server is written down where
it is built). drf-spectacular cannot guess a serializer for those and used to
emit one *error* per view (313) plus a warning per view for the JWT class it
did not know (297), and 48 operation-id collisions -- and, before Phase 13, the
whole schema failed with a ``TypeError`` (a view attribute named ``action``).

- ``TenantAwareJWTScheme`` documents our JWT authentication as the bearer
  scheme it is.
- ``MomCareAutoSchema`` documents a hand-built view as a JSON object in and
  out (the exact fields are in its Postman request and description) instead of
  an error, and makes operation ids unique: a GET whose path ends in an id is
  ``…_retrieve``, the collection is ``…_get``; a description comes only from
  the view's own docstring, never a mixin's.
- ``drop_versioned_alias``: ``/api/v1/`` serves the same views as ``/api/``
  (config/urls.py); the schema lists each route once, under ``/api/``.

Endpoints that matter most to integrators carry real ``extend_schema``
annotations (request and response serializers) on top of this.
"""

from __future__ import annotations

import inspect

from drf_spectacular.contrib.rest_framework_simplejwt import SimpleJWTScheme
from drf_spectacular.openapi import AutoSchema
from drf_spectacular.types import OpenApiTypes
from rest_framework.generics import GenericAPIView

API_V1_PREFIX = "/api/v1/"
_SERIALIZER_HINTS = ("get_serializer", "get_serializer_class", "serializer_class")


class TenantAwareJWTScheme(SimpleJWTScheme):
    target_class = "momcare_platform.core.common.jwt_auth.TenantAwareJWTAuthentication"
    name = "jwtAuth"


class MomCareAutoSchema(AutoSchema):
    def _hand_built(self) -> bool:
        view = self.view
        return not isinstance(view, GenericAPIView) and not any(hasattr(view, hint) for hint in _SERIALIZER_HINTS)

    def get_request_serializer(self):
        if self._hand_built():
            return OpenApiTypes.OBJECT if self.method in ("POST", "PUT", "PATCH") else None
        return super().get_request_serializer()

    def get_response_serializers(self):
        if self._hand_built():
            return OpenApiTypes.OBJECT
        return super().get_response_serializers()

    def get_description(self) -> str:
        """The handler's own docstring, else the view class's *own* docstring.
        The default walks the MRO, so a view without one was described by its
        base or mixin (e.g. the tenant-scoping mixin's internals)."""
        handler = getattr(self.view, self.method.lower(), None)
        doc = getattr(handler, "__doc__", None) or type(self.view).__dict__.get("__doc__") or ""
        return inspect.cleandoc(doc) if doc else ""

    def get_operation_id(self) -> str:
        operation_id = super().get_operation_id()
        if self.method == "GET" and not self._is_list_view():
            base = operation_id.rsplit("_", 1)[0]
            ends_with_id = self.path.rstrip("/").endswith("}")
            return f"{base}_{'retrieve' if ends_with_id else 'get'}"
        return operation_id


def drop_versioned_alias(endpoints, **kwargs):
    """Document each route once, under ``/api/``."""
    return [endpoint for endpoint in endpoints if not endpoint[0].startswith(API_V1_PREFIX)]
