"""VVL Spark-facing authentication — ADR-012.

Mirrors the proven ``pwanimate.api.spark_bridge`` credential model without
importing it (VVL must not depend on pwanimate internals):

1. **Service authentication** — DRF token belonging to an active
   ``ServiceAccount`` named in ``VVL_SPARK_SERVICE_ACCOUNTS``
   (defaults to the existing ``SPARK_BRIDGE_SERVICE_ACCOUNTS`` set so the
   same Spark service identities work).
2. **Indexer identity** — requests carrying ``X-VVL-Indexer: service``
   authenticate as the ADR-015 service-scoped indexer: read capabilities
   are permitted only for ``spark_eligible`` versions and NO delegated
   user is required. This credential can never mint delegations and its
   only write surface is the ack endpoint.
3. **Delegated user** — ``X-Spark-Delegation`` + ``X-Spark-App: spark``
   verified via ``pwanimate.services.spark_delegation``; every capability
   executes as the delegated user through ``VvlAccessPolicy``.
"""

from django.conf import settings
from rest_framework import permissions
from rest_framework.authtoken.models import Token

from pwanimate.services import spark_delegation as delegation
from pwanimate.services.spark_delegation import DelegationError

BRIDGE_APP_ID = 'spark'
DELEGATION_HEADER = 'X-Spark-Delegation'
APP_HEADER = 'X-Spark-App'
INDEXER_HEADER = 'X-VVL-Indexer'
INDEXER_MODE = 'service'

# SARA-C01 capability -> required delegation scope (same vocabulary as
# pwanimate.api.spark_bridge.CAPABILITY_SCOPES).
CAPABILITY_SCOPES = {
    'documents.list': 'documents:read',
    'documents.discover': 'documents:read',
    'documents.resolve': 'documents:read',
    'documents.retrieve': 'documents:read',
    'documents.coverage': 'documents:read',
    'documents.structure': 'documents:read',
    'documents.traverse': 'documents:read',
    'documents.expand': 'documents:read',
    'documents.inspect': 'documents:read',
    'citations.resolve': 'documents:read',
    # WP-F2.1: retrieval allowlist — every docver the delegated user may
    # read. Delegated-user only; never in INDEXER_CAPABILITIES.
    'documents.authorized_versions': 'documents:read',
    # M1: native VVL capabilities — delegated-user only.
    'vvl.catalogue.search': 'documents:read',
    'vvl.documents.resolve_scope': 'documents:read',
    'vvl.documents.summarize': 'documents:read',
}

# Capabilities the indexer identity may call (ADR-015). Mutating surfaces
# (ack) are authorized separately.
INDEXER_CAPABILITIES = frozenset({
    'documents.list', 'documents.discover', 'documents.resolve',
    'documents.retrieve', 'documents.structure', 'documents.traverse',
    'documents.expand', 'documents.coverage', 'documents.inspect',
})


def _enabled() -> bool:
    return bool(getattr(settings, 'VVL_SPARK_ENABLED', False))


def _allowed_service_accounts() -> set:
    raw = getattr(settings, 'VVL_SPARK_SERVICE_ACCOUNTS', None)
    # base.py defaults the setting to '' (env unset) — treat blank as
    # unset so the documented SPARK_BRIDGE_SERVICE_ACCOUNTS fallback
    # actually applies instead of producing an empty allowlist.
    if not raw:
        raw = getattr(settings, 'SPARK_BRIDGE_SERVICE_ACCOUNTS', 'spark-cli')
    return {n.strip() for n in str(raw).split(',') if n.strip()}


def _service_account(request):
    auth = getattr(request, 'auth', None)
    if not isinstance(auth, Token):
        return None
    try:
        sa = request.user.service_account
    except Exception:  # noqa: BLE001
        return None
    if (sa and sa.is_active and sa.name in _allowed_service_accounts()):
        return sa
    return None


def verify_delegation(request, capability: str):
    """Verify X-Spark-Delegation for ``capability``; returns claims or raises."""
    required = CAPABILITY_SCOPES.get(capability)
    if not required:
        from rest_framework.exceptions import PermissionDenied
        raise PermissionDenied('unknown capability')
    token = request.headers.get(DELEGATION_HEADER, '')
    try:
        claims = delegation.verify_delegation_token(
            token, required, expected_app=BRIDGE_APP_ID)
    except DelegationError as exc:
        from rest_framework.exceptions import (AuthenticationFailed,
                                                PermissionDenied)
        if exc.code == 'insufficient_scope':
            raise PermissionDenied(exc.message)
        raise AuthenticationFailed(exc.message)
    user = delegation.delegated_user(claims)
    if user is None:
        from rest_framework.exceptions import AuthenticationFailed
        raise AuthenticationFailed('delegated account unavailable')
    return claims, user


class IsVvlSparkService(permissions.BasePermission):
    """Base: request must carry an authorized Spark service token."""

    message = 'vvl spark service authentication failed'

    def has_permission(self, request, view):
        if not _enabled():
            from rest_framework.exceptions import PermissionDenied
            raise PermissionDenied('vvl spark endpoint is disabled')
        sa = _service_account(request)
        if sa is None:
            from rest_framework.exceptions import PermissionDenied
            raise PermissionDenied('service token required')
        request.vvl_service_account = sa
        return True


class VvlIndexerOrDelegated(IsVvlSparkService):
    """Capability endpoint auth: indexer mode OR delegated user.

    Indexer mode (`X-VVL-Indexer: service`) may call INDEXER_CAPABILITIES
    only, and only against ``spark_eligible`` content — enforced in the
    view via ``access.can_index``.
    """

    def has_permission(self, request, view):
        if not super().has_permission(request, view):
            return False
        if request.headers.get(APP_HEADER, '') != BRIDGE_APP_ID:
            from rest_framework.exceptions import PermissionDenied
            raise PermissionDenied('unknown spark application')

        # DRF runs check_permissions inside initial() BEFORE post() sets
        # ``view.capability`` — the URL kwarg is the authoritative source
        # at this point (F-01). ``view.capability`` remains as fallback for
        # direct has_permission invocations in tests.
        capability = (getattr(view, 'capability', None)
                      or (getattr(view, 'kwargs', None) or {}).get('capability'))
        if request.headers.get(INDEXER_HEADER, '') == INDEXER_MODE:
            if capability not in INDEXER_CAPABILITIES:
                from rest_framework.exceptions import PermissionDenied
                raise PermissionDenied('capability not available to indexer')
            request.vvl_indexer = True
            return True

        request.vvl_indexer = False
        claims, user = verify_delegation(request, capability or '')
        request.vvl_delegation = claims
        request.vvl_user = user
        return True
