"""
Spark capability bridge endpoints (SP-RI04-C).

Spark CLI → Spark native runtime → THIS bridge → Vasto authorization →
authorized application data. Spark never touches the database directly.

Two credential layers are required on every bridge call:

1. **Service authentication** — a DRF token belonging to an active
   ``ServiceAccount`` whose name is in ``SPARK_BRIDGE_SERVICE_ACCOUNTS``.
   Session/cookie authentication is explicitly rejected here: the bridge
   is a service-to-service surface, not a user surface.
2. **Delegated user identity** — ``X-Spark-Delegation`` header carrying a
   short-lived token minted by ``pwanimate.services.spark_delegation``
   from a live interactive user session. The delegated user — never the
   service account — is the identity every capability executes as.

``X-Spark-App`` must name the registered application (``spark``); tokens
issued for any other application are rejected.

Read-only in this milestone: document capabilities delegate to
``SaraCapabilityService``; academic endpoints expose minimum authorized
read projections. No write capability is exposed.
"""

import logging
from typing import Any, Dict

from django.conf import settings
from django.urls import path
from django.utils import timezone
from rest_framework import permissions, status
from rest_framework.exceptions import AuthenticationFailed, PermissionDenied
from rest_framework.authtoken.models import Token
from rest_framework.response import Response
from rest_framework.views import APIView

from pwanimate.services import spark_delegation as delegation
from pwanimate.services.spark_delegation import DelegationError

logger = logging.getLogger(__name__)

BRIDGE_APP_ID = 'spark'
DELEGATION_HEADER = 'X-Spark-Delegation'
APP_HEADER = 'X-Spark-App'
# SP-AUTH-01: OAuth public client allowed to mint delegations. Only access
# tokens issued to this client AND carrying the ``spark:bridge`` scope may
# anchor a delegation — other DOT clients cannot mint Spark authority.
OAUTH_CLIENT_ID = 'spark-cli'
OAUTH_BRIDGE_SCOPE = 'spark:bridge'

# Capability → required delegation scope. Anything unmapped is denied.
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
}

ACADEMIC_SECTIONS = {
    'profile', 'units', 'semester', 'documents', 'textbooks',
    'timetable', 'planner',
}

# Canonical contract error → HTTP map (coordination/05_ERRORS_AND_CANCELLATION).
_ERROR_HTTP = {
    'invalid_request': status.HTTP_400_BAD_REQUEST,
    'invalid_cursor': status.HTTP_400_BAD_REQUEST,
    'cursor_expired': status.HTTP_400_BAD_REQUEST,
    'unsupported_version': status.HTTP_400_BAD_REQUEST,
    'unsupported_capability': status.HTTP_400_BAD_REQUEST,
    'unsupported_inspection': status.HTTP_400_BAD_REQUEST,
    'invalid_scope': status.HTTP_400_BAD_REQUEST,
    'version_unavailable': status.HTTP_404_NOT_FOUND,
    'not_found': status.HTTP_404_NOT_FOUND,
    'forbidden': status.HTTP_403_FORBIDDEN,
    'insufficient_scope': status.HTTP_403_FORBIDDEN,
    'ambiguous': status.HTTP_409_CONFLICT,
    'unauthenticated': status.HTTP_401_UNAUTHORIZED,
    'authorization_expired': status.HTTP_403_FORBIDDEN,
    'consent_revoked': status.HTTP_403_FORBIDDEN,
    'upstream_unavailable': status.HTTP_503_SERVICE_UNAVAILABLE,
    'embedding_unavailable': status.HTTP_503_SERVICE_UNAVAILABLE,
    'unavailable': status.HTTP_503_SERVICE_UNAVAILABLE,
    'budget_exceeded': status.HTTP_429_TOO_MANY_REQUESTS,
    'cancelled': 499,
}


def _bridge_enabled() -> bool:
    return bool(getattr(settings, 'SPARK_BRIDGE_ENABLED', False))


def _allowed_service_accounts() -> set:
    raw = getattr(settings, 'SPARK_BRIDGE_SERVICE_ACCOUNTS', 'spark-cli')
    return {name.strip() for name in str(raw).split(',') if name.strip()}


class IsSparkBridgeRequest(permissions.BasePermission):
    """Service-token + delegated-user authentication for bridge endpoints."""

    message = 'spark bridge authentication failed'

    def has_permission(self, request, view):
        if not _bridge_enabled():
            raise PermissionDenied('spark bridge is disabled')

        # 1. Service credential: DRF token auth must have run and produced a
        #    Token instance. Session auth is not a service credential.
        auth = getattr(request, 'auth', None)
        if not isinstance(auth, Token):
            raise PermissionDenied('service token required')
        try:
            service_account = request.user.service_account
        except Exception:  # noqa: BLE001 — no service_account relation
            raise PermissionDenied('not a service account')
        if (not service_account or not service_account.is_active
                or service_account.name not in _allowed_service_accounts()):
            raise PermissionDenied('service account not authorized for spark bridge')

        # 2. Registered application binding.
        if request.headers.get(APP_HEADER, '') != BRIDGE_APP_ID:
            raise PermissionDenied('unknown spark application')

        # 3. Delegated user identity — failures are authentication failures.
        #    ``required_scope`` may be a single scope or a tuple; a tuple
        #    means "any of these" (used by delegation renewal, which must
        #    work for single-scope delegations too).
        token = request.headers.get(DELEGATION_HEADER, '')
        required = getattr(view, 'required_scope', None)
        if isinstance(required, (list, tuple)):
            required_scopes = [s for s in required if s]
        else:
            required_scopes = [required] if required else []
        if not required_scopes:
            raise PermissionDenied('endpoint has no delegation scope')
        claims = None
        last_exc = None
        for scope in required_scopes:
            try:
                claims = delegation.verify_delegation_token(
                    token, scope, expected_app=BRIDGE_APP_ID)
                break
            except DelegationError as exc:
                last_exc = exc
        if claims is None:
            exc = last_exc or DelegationError('invalid_token', 'bad token')
            if exc.code == 'insufficient_scope':
                raise PermissionDenied(exc.message)
            raise AuthenticationFailed(exc.message)

        user = delegation.delegated_user(claims)
        if user is None:
            raise AuthenticationFailed('delegated account unavailable')

        # Stash verified identities; never trust anything else from headers.
        request.spark_service_account = service_account
        request.spark_delegation = claims
        request.spark_user = user
        return True


def _delegation_error_response(exc: DelegationError) -> Response:
    if exc.code in ('invalid_token', 'token_expired', 'token_revoked',
                    'session_ended', 'unauthenticated', 'no_session',
                    'account_disabled', 'wrong_application'):
        http = status.HTTP_401_UNAUTHORIZED
    elif exc.code in ('invalid_request', 'invalid_scope'):
        http = status.HTTP_400_BAD_REQUEST
    else:
        http = status.HTTP_403_FORBIDDEN
    return Response({
        'error': {'code': exc.code, 'message': exc.message},
    }, status=http)


class SparkDelegationView(APIView):
    """Issue / revoke delegated tokens.

    Two interactive authentication paths are accepted (SP-AUTH-01):

    - Django session auth (legacy password login) — unchanged.
    - OAuth2 Bearer access token from the DOT provider, restricted to the
      ``spark-cli`` public client with the ``spark:bridge`` scope. The
      delegation is anchored to that access token: revoking or rotating it
      ends every delegation it minted.

    Service-account tokens are still rejected — the service credential can
    never mint user delegations for itself.
    """

    permission_classes = [permissions.IsAuthenticated]

    def get_authenticators(self):
        from rest_framework.authentication import (
            SessionAuthentication, TokenAuthentication)
        from users.oauth_bearer import OAuth2AccessTokenAuthentication
        # OAuth first: DRF derives WWW-Authenticate (and thus 401 vs 403)
        # from authenticators[0] only. Bearer failures must stay 401.
        return [OAuth2AccessTokenAuthentication(), SessionAuthentication(),
                TokenAuthentication()]

    @staticmethod
    def _oauth_access_token(request):
        """Return the DOT AccessToken when the caller authenticated via OAuth."""
        from oauth2_provider.models import get_access_token_model
        AccessToken = get_access_token_model()
        auth = getattr(request, 'auth', None)
        if isinstance(auth, AccessToken):
            return auth
        return None

    @staticmethod
    def _check_oauth_scope(request, access_token):
        application = getattr(access_token, 'application', None)
        client_id = getattr(application, 'client_id', None)
        if client_id != OAUTH_CLIENT_ID:
            # Authenticated but issued to a different client — an
            # authorization failure (403), not an authentication one.
            raise PermissionDenied('access token was not issued to spark-cli')
        scopes = set(str(access_token.scope or '').split())
        if OAUTH_BRIDGE_SCOPE not in scopes:
            raise PermissionDenied(
                f'access token lacks required scope {OAUTH_BRIDGE_SCOPE}')

    def post(self, request):
        if not _bridge_enabled():
            return Response({'error': {'code': 'unavailable',
                                       'message': 'spark bridge is disabled'}},
                            status=status.HTTP_404_NOT_FOUND)
        # A service account must not mint delegations — it has no interactive
        # session of its own in the intended flow, but guard explicitly.
        if hasattr(request.user, 'service_account'):
            return Response({'error': {'code': 'forbidden',
                                       'message': 'service accounts cannot delegate'}},
                            status=status.HTTP_403_FORBIDDEN)
        payload = request.data if isinstance(request.data, dict) else {}
        scopes = payload.get('scopes')
        access_token = self._oauth_access_token(request)
        try:
            if access_token is not None:
                self._check_oauth_scope(request, access_token)
                issued = delegation.issue_delegation_token(
                    request.user, scopes=scopes,
                    oauth_access_token=access_token)
            else:
                issued = delegation.issue_delegation_token(
                    request.user, request.session, scopes=scopes)
        except DelegationError as exc:
            return _delegation_error_response(exc)
        return Response({
            'app_id': issued['app_id'],
            'delegation_token': issued['token'],
            'jti': issued['jti'],
            'expires_at': issued['expires_at'],
            'scopes': issued['scopes'],
            'token_type': 'Bearer',
        }, status=status.HTTP_201_CREATED)

    def delete(self, request):
        if not _bridge_enabled():
            return Response({'error': {'code': 'unavailable',
                                       'message': 'spark bridge is disabled'}},
                            status=status.HTTP_404_NOT_FOUND)
        payload = request.data if isinstance(request.data, dict) else {}
        if payload.get('all'):
            # Logout semantics: revoke every active delegation for this user.
            # For OAuth-anchored delegations the caller should additionally
            # revoke the OAuth token at /o/revoke_token/ — anchored entries
            # then fail closed even if the cache marker was lost.
            count = delegation.revoke_all_for_user(request.user.pk)
            return Response({'revoked': True, 'count': count})
        jti = payload.get('jti') or request.query_params.get('jti')
        if not jti:
            return Response({'error': {'code': 'invalid_request',
                                       'message': 'jti is required'}},
                            status=status.HTTP_400_BAD_REQUEST)
        revoked = delegation.revoke_delegation_token(str(jti), request.user.pk)
        if not revoked:
            return Response({'error': {'code': 'not_found',
                                       'message': 'no active delegation with that jti'}},
                            status=status.HTTP_404_NOT_FOUND)
        return Response({'revoked': True})


class SparkDelegationRenewView(APIView):
    """POST /api/spark/v1/delegation/renew/ — exchange a still-valid
    delegation for a fresh one (WP5).

    Authenticated by the service token plus the delegation token itself.
    The replacement keeps the same user and anchor credential, can only
    narrow scopes, expires no later than the anchor, and revokes the
    superseded jti. Callers must renew BEFORE expiry — an expired or
    revoked token cannot be renewed; the recovery path is a fresh OAuth
    access token → POST /delegation/.
    """

    required_scope = ('documents:read', 'academic:read')
    permission_classes = [IsSparkBridgeRequest]

    def get_authenticators(self):
        from rest_framework.authentication import TokenAuthentication
        return [TokenAuthentication()]

    def post(self, request):
        if not _bridge_enabled():
            return Response({'error': {'code': 'unavailable',
                                       'message': 'spark bridge is disabled'}},
                            status=status.HTTP_404_NOT_FOUND)
        payload = request.data if isinstance(request.data, dict) else {}
        scopes = payload.get('scopes')
        claims = request.spark_delegation
        try:
            issued = delegation.renew_delegation_token(claims, scopes=scopes)
        except DelegationError as exc:
            return _delegation_error_response(exc)
        logger.info('spark delegation renew jti=%s uid=%s',
                    issued['jti'], request.spark_user.pk)
        return Response({
            'app_id': issued['app_id'],
            'delegation_token': issued['token'],
            'jti': issued['jti'],
            'expires_at': issued['expires_at'],
            'scopes': issued['scopes'],
            'token_type': 'Bearer',
        }, status=status.HTTP_201_CREATED)


class SparkCapabilityBridgeView(APIView):
    """POST /api/spark/v1/capabilities/<capability>/ — SARA document
    capabilities executed as the delegated user."""

    required_scope = 'documents:read'
    permission_classes = [IsSparkBridgeRequest]

    def get_authenticators(self):
        from rest_framework.authentication import TokenAuthentication
        return [TokenAuthentication()]

    def post(self, request, capability):
        scope = CAPABILITY_SCOPES.get(capability)
        if scope is None:
            # SIX-I01-B WP1: unsupported capabilities return a FULL
            # CapabilityResponseEnvelope — request_id, contract_version,
            # provenance and a non-retryable deterministic error — so
            # strict-schema clients classify it cleanly instead of a
            # contract_violation. `invalid_request` is the canonical code:
            # the TS taxonomy has no dedicated unsupported-capability code
            # and Spark maps this message to its permanent classification.
            import uuid as _uuid
            from django.utils import timezone as _tz
            from pwanimate.retrieval.capabilities import ids as _cid
            user = getattr(request, 'spark_user', None)
            claims = getattr(request, 'spark_delegation', {}) or {}
            logger.info('spark bridge capability=%s jti=%s uid=%s '
                        'status=error code=unsupported_capability',
                        capability, claims.get('jti'),
                        getattr(user, 'pk', None))
            return Response({
                'contract_version': '2.0',
                'capability': capability,
                'request_id': f'req:{_uuid.uuid4()}',
                'status': 'error',
                'error': {'code': 'invalid_request',
                          'message': (f'capability {capability} is not '
                                      'supported by this provider'),
                          'retryable': False,
                          # Canonical enum has no unsupported-capability
                          # code; this machine-readable reason lets clients
                          # and the frontend distinguish a permanent
                          # capability gap from malformed input without
                          # leaving the schema.
                          'details': {'reason': 'unsupported_capability'}},
                'provenance': {
                    'provider_id': _cid.provider_id(),
                    'capability': capability,
                    'pipeline_revision': 'spark-bridge-v1',
                    'generated_at': _tz.now().isoformat(),
                },
            }, status=status.HTTP_400_BAD_REQUEST)

        user = request.spark_user
        payload = request.data if isinstance(request.data, dict) else {}
        claims = request.spark_delegation

        # SP-I01-B: the transport forwards the tool execution budget as a
        # header when the capability envelope carried none (the e09 tool
        # layer bounds every capability call by its descriptor timeout).
        # Apply it as the retrieval deadline so the server enforces the
        # same bound the client will time out at. Clamped by the service.
        if capability == 'documents.retrieve' and not (
                isinstance(payload.get('budget'), dict)
                and payload['budget'].get('deadline_ms')):
            raw_budget = request.headers.get('X-Execution-Budget-Ms', '')
            if raw_budget:
                try:
                    budget_ms = max(1, min(int(raw_budget), 120_000))
                except (TypeError, ValueError):
                    budget_ms = None
                if budget_ms:
                    payload = {
                        **payload,
                        'budget': {'deadline_ms': budget_ms, 'max_iterations': 1},
                    }

        from pwanimate.retrieval.capabilities.service import SaraCapabilityService
        service = SaraCapabilityService()
        offered_version = (
            request.headers.get('X-SARA-Contract-Version', '')
            or payload.get('contract_version'))
        # No Django session exists on the service-token path; the service
        # falls back to the spec-defined deterministic per-principal session
        # binding (sess:api:principal:user:<pk>) for cursor mint/verify.
        envelope = service.execute(
            capability, payload, user,
            request_id=request.headers.get('X-Request-ID', ''),
            correlation_id=request.headers.get('X-Correlation-ID', ''),
            offered_contract_version=offered_version or None)

        # Transport sanitation: the canonical EvidenceBundle schema has no
        # `degraded_legs` key; the same signal is already carried by
        # `gaps` (e.g. failed_embedding). Drop the non-contract key so
        # strict-schema clients fail closed only on real violations.
        if (isinstance(envelope.get('payload'), dict)
                and 'degraded_legs' in envelope['payload']):
            envelope['payload'] = {
                k: v for k, v in envelope['payload'].items()
                if k != 'degraded_legs'}

        # Audit: service + delegated user + jti + capability + contract
        # request id + run id + deadline — never payload content.
        logger.info(
            'spark bridge capability=%s jti=%s uid=%s status=%s req=%s '
            'run=%s budget_ms=%s',
            capability, claims.get('jti'), user.pk,
            envelope.get('status'), envelope.get('request_id'),
            request.headers.get('X-Run-Id', ''),
            (payload.get('budget') or {}).get('deadline_ms', ''),
        )

        http_status = status.HTTP_200_OK
        if envelope.get('status') == 'error':
            code = (envelope.get('error') or {}).get('code', 'internal')
            http_status = _ERROR_HTTP.get(code, status.HTTP_500_INTERNAL_SERVER_ERROR)
        return Response(envelope, status=http_status)


# ---------------------------------------------------------------------------
# Academic read projections — minimum authorized read surface
# ---------------------------------------------------------------------------

def _academic_summary(user, persist_resolution: bool = False) -> Dict[str, Any]:
    from documents.academic.services import StudentAcademicEnrollmentService
    # Bridge projections are READ paths: they must not mutate the user row.
    # ``persist_resolution=False`` skips the fallback write-back inside
    # get_student_academic_summary; interactive surfaces keep the default
    # True so institutional profile synchronization is unchanged (WP6).
    summary = StudentAcademicEnrollmentService.get_student_academic_summary(
        user, persist_resolution=persist_resolution)

    def _unit_ref(u):
        return {
            'id': getattr(u, 'id', None),
            'code': getattr(u, 'code', ''),
            'name': getattr(u, 'name', ''),
            'level': getattr(u, 'level', None),
            'credit_hours': getattr(u, 'credit_hours', None),
        }

    semester = summary.get('semester')
    academic_year = summary.get('academic_year')
    return {
        'user_id': user.pk,
        'username': user.username,
        'programme': _unit_ref(summary['programme']) if summary.get('programme') else None,
        'programme_code': summary.get('programme_code', ''),
        'programme_name': summary.get('programme_name', ''),
        'department_name': summary.get('department_name', ''),
        'faculty_name': summary.get('faculty_name', ''),
        'school_name': summary.get('school_name', ''),
        'academic_level': {
            'id': summary.get('academic_level_id'),
            'number': summary.get('academic_level_number'),
            'name': summary.get('academic_level_name'),
        },
        'semester': {
            'id': getattr(semester, 'id', summary.get('semester_id')),
            'number': getattr(semester, 'number', summary.get('semester_number')),
            'name': getattr(semester, 'name', None) or summary.get('semester_display'),
        } if (semester or summary.get('semester_id')) else None,
        'academic_year': {
            'id': getattr(academic_year, 'id', None),
            'code': getattr(academic_year, 'code', summary.get('academic_year_code', '')),
        } if academic_year else None,
        'enrolled_units': summary.get('enrolled_units', []),
        'enrolled_count': summary.get('enrolled_count', 0),
    }


def _document_card(doc, unit_codes=None) -> Dict[str, Any]:
    version = doc.versions.filter(is_latest=True).first() or doc.versions.order_by('-version_number').first()
    authors = [
        a.name or (a.user.get_full_name() or a.user.username if a.user else '')
        for a in doc.authors.all()[:5]
    ]
    return {
        'document_id': doc.pk,
        'share_ref': str(doc.share_id),
        'title': doc.title,
        'category': doc.category.code if doc.category else None,
        'language': doc.language,
        'visibility': doc.visibility,
        'status': doc.status,
        'version_number': version.version_number if version else None,
        'authors': [a for a in authors if a],
        'academic_unit_codes': unit_codes or [],
        'published_at': doc.published_at.isoformat() if doc.published_at else None,
        'updated_at': doc.updated_at.isoformat() if doc.updated_at else None,
    }


def _unit_document_associations(user):
    """Enrolled units → authorized documents, via DocumentAccessPolicy only."""
    from documents.access_policy import DocumentAccessPolicy
    from documents.models import DocumentAcademicUnit

    summary = _academic_summary(user)
    unit_ids = [u['id'] for u in summary['enrolled_units'] if u.get('id')]
    docs = (DocumentAccessPolicy.authorized_documents(user)
            .prefetch_related('academic_units__academic_unit', 'authors', 'versions', 'category')
            .order_by('-updated_at')[:200])

    associations = []
    for link in (DocumentAcademicUnit.objects
                 .filter(academic_unit_id__in=unit_ids)
                 .select_related('academic_unit', 'document__category')[:500]):
        doc = link.document
        if not DocumentAccessPolicy.can_read(user, doc):
            continue  # never leak existence of unauthorized docs
        associations.append({
            'document_id': doc.pk,
            'title': doc.title,
            'category': doc.category.code if doc.category else None,
            'academic_unit': {
                'id': link.academic_unit_id,
                'code': link.academic_unit.code,
                'name': link.academic_unit.name,
            },
            'is_primary': link.is_primary,
        })
    return associations


class SparkAcademicBridgeView(APIView):
    """GET /api/spark/v1/academic/<section>/ — minimum authorized academic
    read projections for the delegated user."""

    required_scope = 'academic:read'
    permission_classes = [IsSparkBridgeRequest]

    def get_authenticators(self):
        from rest_framework.authentication import TokenAuthentication
        return [TokenAuthentication()]

    def get(self, request, section):
        if section not in ACADEMIC_SECTIONS:
            return Response({'error': {'code': 'not_found',
                                       'message': f'unknown academic section {section}'}},
                            status=status.HTTP_404_NOT_FOUND)
        user = request.spark_user
        claims = request.spark_delegation

        try:
            if section == 'profile':
                body = {'profile': _academic_summary(user)}
            elif section == 'units':
                # SIX-I01-B WP6: one summary computation per request —
                # previously get_student_academic_summary ran 3x.
                summary = _academic_summary(user)
                body = {'units': summary['enrolled_units'],
                        'count': summary['enrolled_count']}
            elif section == 'semester':
                summary = _academic_summary(user)
                body = {'semester': summary['semester'],
                        'academic_year': summary['academic_year'],
                        'academic_level': summary['academic_level']}
            elif section == 'documents':
                body = {'associations': _unit_document_associations(user)}
            elif section == 'textbooks':
                body = self._textbooks(user)
            elif section == 'timetable':
                body = self._timetable(user)
            elif section == 'planner':
                body = self._planner(user)
        except Exception:  # noqa: BLE001 — sanitized error boundary
            logger.exception('spark academic section %s failed', section)
            return Response({'error': {'code': 'internal',
                                       'message': 'academic data unavailable'}},
                            status=status.HTTP_500_INTERNAL_SERVER_ERROR)

        logger.info('spark academic section=%s jti=%s uid=%s',
                    section, claims.get('jti'), user.pk)
        return Response(body)

    # -- section serializers -------------------------------------------------

    def _textbooks(self, user):
        """Prescribed/recommended textbook *candidates*.

        Vasto has no authoritative prescribed-textbook designation, so this
        returns candidates with explicit uncertainty — never a manufactured
        "main textbook".
        """
        from documents.access_policy import DocumentAccessPolicy

        docs = (DocumentAccessPolicy.authorized_documents(user)
                .filter(category__code='book')
                .prefetch_related('academic_units__academic_unit', 'authors', 'versions', 'category')
                .order_by('title')[:100])
        candidates = []
        for doc in docs:
            card = _document_card(doc)
            card['designation'] = 'candidate'
            card['prescribed'] = False
            unit_codes = sorted({
                link.academic_unit.code
                for link in doc.academic_units.all()
                if link.academic_unit_id
            })
            card['academic_unit_codes'] = unit_codes
            candidates.append(card)
        return {
            'prescribed_textbook_designation': 'none',
            'uncertainty': ('Vasto does not record an authoritative prescribed '
                            'textbook; candidates are inferred from category and '
                            'academic-unit associations only.'),
            'candidates': candidates,
        }

    def _timetable(self, user):
        from documents.academic.models import ProgrammeTimetable
        from documents.academic.services import StudentAcademicEnrollmentService
        from documents.academic.timetable_service import (
            ProgrammeTimetableManager, TimetableType)

        summary = _academic_summary(user)
        programme = None
        level = None
        if summary.get('programme'):
            from documents.models import Programme, AcademicLevel
            programme = Programme.objects.filter(pk=summary['programme']['id']).first()
            level = AcademicLevel.objects.filter(
                pk=summary['academic_level']['id']).first() if summary['academic_level'] else None
        timetable = ProgrammeTimetableManager.get_active_timetable(
            institution=getattr(user, 'institution', None),
            programme=programme,
            academic_level=level,
            semester=getattr(user, 'semester', None),
            timetable_type=TimetableType.LECTURE,
        )
        if not timetable:
            return {'active': False, 'timetable': None}
        return {
            'active': True,
            'timetable': {
                'id': timetable.id,
                'title': timetable.title,
                'revision_number': timetable.revision_number,
                'programme': timetable.programme.code if timetable.programme else None,
                'academic_level': timetable.academic_level.name if timetable.academic_level else None,
                'semester': str(timetable.semester) if timetable.semester else None,
                'schedule_data': timetable.schedule_data,
                'updated_at': timetable.updated_at.isoformat(),
            },
        }

    def _planner(self, user):
        from pwanimate.models import SparkStudyBlock, SparkStudyPlan

        plans = [
            {
                'id': str(p.id),
                'title': p.title,
                'objective': p.objective,
                'sessions': p.sessions,
                'created_at': p.created_at.isoformat(),
            }
            for p in SparkStudyPlan.objects.filter(user=user).order_by('-created_at')[:20]
        ]
        now = timezone.now()
        blocks = [
            {
                'id': str(b.id),
                'title': b.title,
                'unit_label': b.unit_label,
                'scheduled_at': b.scheduled_at.isoformat(),
                'minutes': b.minutes,
                'status': b.status,
                'recurrence': b.recurrence,
            }
            for b in SparkStudyBlock.objects.filter(
                user=user, status='scheduled', scheduled_at__gte=now
            ).order_by('scheduled_at')[:50]
        ]
        return {'study_plans': plans, 'upcoming_blocks': blocks}


from pwanimate.api.spark_engine import (
    SparkEngineConfigView, SparkEngineProxyView)


urlpatterns = [
    # User-facing delegation management (interactive session auth).
    path('delegation/', SparkDelegationView.as_view(), name='spark_delegation'),
    path('delegation/renew/', SparkDelegationRenewView.as_view(),
         name='spark_delegation_renew'),
    # Service-facing capability + academic surface.
    path('capabilities/<str:capability>/',
         SparkCapabilityBridgeView.as_view(), name='spark_capability'),
    path('academic/<str:section>/',
         SparkAcademicBridgeView.as_view(), name='spark_academic'),
    # SP-LIVE-01: session-authenticated gateway to the independent Spark
    # Engine. ``config/`` reports the server-controlled routing flag;
    # ``v0/<path>`` proxies the engine protocol with signed assertions.
    path('engine/config/', SparkEngineConfigView.as_view(),
         name='spark_engine_config'),
    path('engine/v0/<path:path>', SparkEngineProxyView.as_view(),
         name='spark_engine_proxy'),
    path('engine/v0/', SparkEngineProxyView.as_view(),
         name='spark_engine_proxy_root'),
]
