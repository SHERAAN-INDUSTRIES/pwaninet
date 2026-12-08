"""
SP-RI04-C tests — Spark capability bridge authentication, delegated
identity, scope enforcement and isolation.

All fixtures are synthetic; no real student data. Covers:

- delegation issuance requires an interactive session (not service token)
- service account allowlist + DRF token requirement
- application binding (X-Spark-App)
- delegation expiry, revocation, wrong-app, insufficient scope
- session-ended invalidation (logout kills delegations)
- cross-user isolation: capabilities execute as the DELEGATED user
- feature flag disabled → bridge unavailable
- sanitized errors (no internals leaked)
"""

import uuid
from unittest import mock
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.test import TestCase, override_settings
from rest_framework.authtoken.models import Token
from rest_framework.test import APIClient

from users.models import ServiceAccount

User = get_user_model()

DELEGATION_URL = '/api/spark/delegation/'
CAP_URL = '/api/spark/capabilities/{cap}/'
ACADEMIC_URL = '/api/spark/academic/{section}/'


def _enable():
    return override_settings(SPARK_BRIDGE_ENABLED=True,
                             SPARK_BRIDGE_SERVICE_ACCOUNTS='spark-cli',
                             SPARK_BRIDGE_DELEGATION_TTL_SECONDS=900)


class BridgeBase(TestCase):
    def setUp(self):
        self.user = User.objects.create_user(username='student_a', password='pw')
        self.other = User.objects.create_user(username='student_b', password='pw')
        self.svc_user = User.objects.create_user(username='spark_svc', password=None)
        self.svc_user.set_unusable_password()
        self.svc_user.save()
        ServiceAccount.objects.create(user=self.svc_user, name='spark-cli', is_active=True)
        self.svc_token = Token.objects.create(user=self.svc_user)
        self.plain_user = User.objects.create_user(username='plain', password='pw')
        self.plain_token = Token.objects.create(user=self.plain_user)

    def _session_client(self, user):
        c = APIClient()
        c.force_login(user)
        return c

    def _issue(self, user=None, scopes=None):
        client = self._session_client(user or self.user)
        body = {'scopes': scopes} if scopes else {}
        resp = client.post(DELEGATION_URL, body, format='json')
        assert resp.status_code == 201, resp.content
        return resp.json()

    def _bridge_client(self, delegation_token, app='spark', token=None):
        c = APIClient()
        c.credentials(
            HTTP_AUTHORIZATION=f'Token {(token or self.svc_token).key}',
            HTTP_X_SPARK_APP=app,
            HTTP_X_SPARK_DELEGATION=delegation_token,
        )
        return c


@_enable()
class DelegationIssuanceTests(BridgeBase):
    def test_issue_returns_token_and_metadata(self):
        issued = self._issue()
        self.assertIn('delegation_token', issued)
        self.assertEqual(issued['app_id'], 'spark')
        self.assertEqual(set(issued['scopes']),
                         {'documents:read', 'academic:read'})
        self.assertTrue(issued['jti'])

    def test_issue_scoped_subset(self):
        issued = self._issue(scopes=['documents:read'])
        self.assertEqual(issued['scopes'], ['documents:read'])

    def test_issue_rejects_unknown_scope(self):
        client = self._session_client(self.user)
        resp = client.post(DELEGATION_URL,
                           {'scopes': ['admin:all']}, format='json')
        self.assertEqual(resp.status_code, 400)

    def test_issue_requires_session(self):
        c = APIClient()
        resp = c.post(DELEGATION_URL, {}, format='json')
        self.assertIn(resp.status_code, (401, 403))

    def test_service_account_cannot_self_delegate(self):
        client = self._session_client(self.svc_user)
        resp = client.post(DELEGATION_URL, {}, format='json')
        self.assertEqual(resp.status_code, 403)

    def test_revoke_single_token(self):
        issued = self._issue()
        client = self._session_client(self.user)
        resp = client.delete(DELEGATION_URL, {'jti': issued['jti']}, format='json')
        self.assertEqual(resp.status_code, 200)
        # Token no longer verifies.
        bridge = self._bridge_client(issued['delegation_token'])
        resp = bridge.get(ACADEMIC_URL.format(section='profile'))
        self.assertEqual(resp.status_code, 401)

    def test_cannot_revoke_other_users_token(self):
        issued = self._issue(self.user)
        client = self._session_client(self.other)
        resp = client.delete(DELEGATION_URL, {'jti': issued['jti']}, format='json')
        self.assertEqual(resp.status_code, 404)
        # Still valid for its owner.
        bridge = self._bridge_client(issued['delegation_token'])
        self.assertEqual(
            bridge.get(ACADEMIC_URL.format(section='profile')).status_code, 200)

    def test_logout_ends_delegation(self):
        client = self._session_client(self.user)
        resp = client.post(DELEGATION_URL, {}, format='json')
        self.assertEqual(resp.status_code, 201, resp.content)
        issued = resp.json()
        client.post('/accounts/logout/')
        bridge = self._bridge_client(issued['delegation_token'])
        resp = bridge.get(ACADEMIC_URL.format(section='profile'))
        self.assertEqual(resp.status_code, 401)


@_enable()
class BridgeAuthTests(BridgeBase):
    def setUp(self):
        super().setUp()
        self.delegation = self._issue()
        self.token = self.delegation['delegation_token']

    def test_disabled_flag_blocks_bridge(self):
        with override_settings(SPARK_BRIDGE_ENABLED=False):
            bridge = self._bridge_client(self.token)
            self.assertEqual(
                bridge.get(ACADEMIC_URL.format(section='profile')).status_code,
                403)

    def test_session_auth_rejected_on_bridge(self):
        """A browser session cookie is NOT a service credential."""
        c = self._session_client(self.user)
        resp = c.get(ACADEMIC_URL.format(section='profile'),
                     HTTP_X_SPARK_APP='spark',
                     HTTP_X_SPARK_DELEGATION=self.token)
        self.assertEqual(resp.status_code, 403)

    def test_non_service_token_rejected(self):
        bridge = self._bridge_client(self.token, token=self.plain_token)
        self.assertEqual(
            bridge.get(ACADEMIC_URL.format(section='profile')).status_code, 403)

    def test_inactive_service_account_rejected(self):
        sa = self.svc_user.service_account
        sa.is_active = False
        sa.save()
        bridge = self._bridge_client(self.token)
        self.assertEqual(
            bridge.get(ACADEMIC_URL.format(section='profile')).status_code, 403)

    def test_unlisted_service_account_rejected(self):
        other_svc = User.objects.create_user(username='other_svc', password=None)
        other_svc.set_unusable_password()
        other_svc.save()
        ServiceAccount.objects.create(user=other_svc, name='not-spark', is_active=True)
        tok = Token.objects.create(user=other_svc)
        bridge = self._bridge_client(self.token, token=tok)
        self.assertEqual(
            bridge.get(ACADEMIC_URL.format(section='profile')).status_code, 403)

    def test_wrong_app_header_rejected(self):
        bridge = self._bridge_client(self.token, app='evil-app')
        self.assertEqual(
            bridge.get(ACADEMIC_URL.format(section='profile')).status_code, 403)

    def test_missing_delegation_rejected(self):
        c = APIClient()
        c.credentials(HTTP_AUTHORIZATION=f'Token {self.svc_token.key}',
                      HTTP_X_SPARK_APP='spark')
        self.assertEqual(
            c.get(ACADEMIC_URL.format(section='profile')).status_code, 401)

    def test_tampered_delegation_rejected(self):
        bridge = self._bridge_client(self.token[:-2] + 'xx')
        self.assertEqual(
            bridge.get(ACADEMIC_URL.format(section='profile')).status_code, 401)

    def test_expired_claims_rejected(self):
        """A correctly-signed token with elapsed exp fails closed."""
        from django.core import signing
        from django.core.cache import cache
        from django.utils import timezone
        from datetime import timedelta
        from pwanimate.services import spark_delegation as delegation

        jti = uuid.uuid4().hex
        now = timezone.now()
        past = int((now - timedelta(seconds=30)).timestamp())
        payload = {'v': 1, 'app': 'spark', 'uid': self.user.pk, 'jti': jti,
                   'scopes': ['academic:read'], 'iat': past - 60, 'exp': past}
        token = signing.dumps(payload, salt=delegation.SALT, compress=True)
        cache.set(delegation._registry_key(jti),
                  {'uid': self.user.pk, 'session_key': 'x',
                   'scopes': ['academic:read'], 'exp': past}, timeout=60)
        with self.assertRaises(delegation.DelegationError) as ctx:
            delegation.verify_delegation_token(token, 'academic:read')
        self.assertEqual(ctx.exception.code, 'token_expired')

    def test_wrong_app_token_rejected(self):
        from django.core import signing
        from pwanimate.services import spark_delegation as delegation

        jti = uuid.uuid4().hex
        payload = {'v': 1, 'app': 'other-app', 'uid': self.user.pk,
                   'jti': jti, 'scopes': ['academic:read'],
                   'iat': 0, 'exp': 9999999999}
        token = signing.dumps(payload, salt=delegation.SALT, compress=True)
        with self.assertRaises(delegation.DelegationError) as ctx:
            delegation.verify_delegation_token(token, 'academic:read',
                                               expected_app='spark')
        self.assertEqual(ctx.exception.code, 'wrong_application')

    def test_insufficient_scope_rejected(self):
        issued = self._issue(scopes=['academic:read'])
        bridge = self._bridge_client(issued['delegation_token'])
        resp = bridge.post(CAP_URL.format(cap='documents.list'), {}, format='json')
        self.assertEqual(resp.status_code, 403)

    def test_academic_scope_allows_profile(self):
        issued = self._issue(scopes=['academic:read'])
        bridge = self._bridge_client(issued['delegation_token'])
        resp = bridge.get(ACADEMIC_URL.format(section='profile'))
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(resp.json()['profile']['user_id'], self.user.pk)

    def test_documents_scope_blocks_academic(self):
        issued = self._issue(scopes=['documents:read'])
        bridge = self._bridge_client(issued['delegation_token'])
        self.assertEqual(
            bridge.get(ACADEMIC_URL.format(section='profile')).status_code, 403)

    def test_cross_user_isolation(self):
        """Delegation for user A must never resolve user B's data."""
        issued = self._issue(self.user)
        bridge = self._bridge_client(issued['delegation_token'])
        resp = bridge.get(ACADEMIC_URL.format(section='profile'))
        self.assertEqual(resp.json()['profile']['user_id'], self.user.pk)
        self.assertNotEqual(resp.json()['profile']['user_id'], self.other.pk)

    def test_unknown_academic_section_404(self):
        bridge = self._bridge_client(self.token)
        self.assertEqual(
            bridge.get(ACADEMIC_URL.format(section='secrets')).status_code, 404)

    def test_unsupported_capability_explicit_error(self):
        bridge = self._bridge_client(self.token)
        resp = bridge.post(CAP_URL.format(cap='documents.teleport'), {}, format='json')
        self.assertEqual(resp.status_code, 400)
        body = resp.json()
        # SIX-I01-B WP1: full canonical envelope — strict-schema clients
        # must see request_id/provenance, not a bare error object.
        self.assertEqual(body['contract_version'], '2.0')
        self.assertEqual(body['capability'], 'documents.teleport')
        self.assertTrue(body['request_id'].startswith('req:'))
        self.assertEqual(body['status'], 'error')
        self.assertEqual(body['error']['code'], 'invalid_request')
        self.assertFalse(body['error']['retryable'])
        self.assertEqual(body['provenance']['provider_id'], 'provider:vasto')
        self.assertEqual(body['error']['details']['reason'],
                         'unsupported_capability')

    def test_native_intelligence_capabilities_not_exposed(self):
        """WP4: checkpoint/memory/progress are Spark-native — the bridge
        must keep rejecting them with the canonical non-retryable error."""
        bridge = self._bridge_client(self.token)
        for cap in ('checkpoint.get', 'checkpoint.update',
                    'memory.recall', 'academic.progress.get'):
            resp = bridge.post(CAP_URL.format(cap=cap), {}, format='json')
            self.assertEqual(resp.status_code, 400, cap)
            body = resp.json()
            self.assertEqual(body['status'], 'error')
            self.assertFalse(body['error']['retryable'], cap)
            self.assertEqual(body['error']['details']['reason'],
                             'unsupported_capability', cap)

    def test_delegation_in_response_has_no_secrets(self):
        """Issuance response must not leak session keys or internals."""
        issued = self._issue()
        self.assertNotIn('session_key', str(issued))
        self.assertNotIn(self.user.password or '', str(issued))


RENEW_URL = '/api/spark/delegation/renew/'


@_enable()
class DelegationRenewalTests(BridgeBase):
    """SIX-I01-B WP5: mid-run delegation renewal through the existing
    service-token + delegation credential. Renewal must never extend
    access past the anchoring session and must retire the old jti."""

    def test_renew_returns_fresh_token_and_revokes_old(self):
        issued = self._issue()
        old_token = issued['delegation_token']
        bridge = self._bridge_client(old_token)
        resp = bridge.post(RENEW_URL, {}, format='json')
        self.assertEqual(resp.status_code, 201, resp.content)
        renewed = resp.json()
        self.assertNotEqual(renewed['jti'], issued['jti'])
        self.assertEqual(renewed['app_id'], 'spark')
        self.assertEqual(set(renewed['scopes']),
                         {'documents:read', 'academic:read'})
        # Old jti is retired — new calls with it fail closed.
        stale = self._bridge_client(old_token)
        self.assertEqual(
            stale.get(ACADEMIC_URL.format(section='profile')).status_code, 401)
        # New token works.
        fresh = self._bridge_client(renewed['delegation_token'])
        resp = fresh.get(ACADEMIC_URL.format(section='profile'))
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(resp.json()['profile']['user_id'], self.user.pk)

    def test_renew_can_narrow_but_never_widen_scopes(self):
        issued = self._issue(scopes=['academic:read'])
        bridge = self._bridge_client(issued['delegation_token'])
        # Narrowing is allowed.
        resp = bridge.post(RENEW_URL, {'scopes': ['academic:read']},
                           format='json')
        self.assertEqual(resp.status_code, 201, resp.content)
        # Widening beyond the original grant is rejected.
        issued2 = self._issue(scopes=['academic:read'])
        bridge2 = self._bridge_client(issued2['delegation_token'])
        resp = bridge2.post(RENEW_URL,
                            {'scopes': ['documents:read']}, format='json')
        self.assertEqual(resp.status_code, 400)
        self.assertEqual(resp.json()['error']['code'], 'invalid_scope')

    def test_renew_rejects_expired_or_revoked_token(self):
        issued = self._issue()
        # Revoke via the user-facing endpoint, then attempt renewal.
        client = self._session_client(self.user)
        client.delete(DELEGATION_URL, {'jti': issued['jti']}, format='json')
        bridge = self._bridge_client(issued['delegation_token'])
        resp = bridge.post(RENEW_URL, {}, format='json')
        self.assertEqual(resp.status_code, 401)

    def test_renew_requires_service_token_and_app_binding(self):
        issued = self._issue()
        # Plain user token is not a service credential.
        c = APIClient()
        c.credentials(
            HTTP_AUTHORIZATION=f'Token {self.plain_token.key}',
            HTTP_X_SPARK_APP='spark',
            HTTP_X_SPARK_DELEGATION=issued['delegation_token'])
        self.assertEqual(c.post(RENEW_URL, {}, format='json').status_code, 403)
        # Missing app binding.
        bridge = self._bridge_client(issued['delegation_token'], app='')
        self.assertEqual(bridge.post(RENEW_URL, {}, format='json').status_code,
                         403)

    def test_renewed_token_still_dies_with_session(self):
        client = self._session_client(self.user)
        resp = client.post(DELEGATION_URL, {}, format='json')
        issued = resp.json()
        bridge = self._bridge_client(issued['delegation_token'])
        renewed = bridge.post(RENEW_URL, {}, format='json').json()
        # Logout kills the anchor — the renewed token must fail too.
        client.post('/accounts/logout/')
        fresh = self._bridge_client(renewed['delegation_token'])
        self.assertEqual(
            fresh.get(ACADEMIC_URL.format(section='profile')).status_code, 401)


@_enable()
class AcademicProjectionTests(BridgeBase):
    """SP-I01-B WP6: bridge academic projections must be read-only and
    must not recompute the academic summary repeatedly per request."""

    def setUp(self):
        super().setUp()
        self.delegation = self._issue()
        self.bridge = self._bridge_client(self.delegation['delegation_token'])

    def test_sections_are_read_only_and_summary_computed_once_each(self):
        from documents.academic.services import (
            StudentAcademicEnrollmentService,
        )

        original = (
            StudentAcademicEnrollmentService.get_student_academic_summary)
        calls = []

        def counting(user, persist_resolution=True):
            calls.append(persist_resolution)
            return original(user, persist_resolution=persist_resolution)

        with mock.patch.object(
                StudentAcademicEnrollmentService,
                'get_student_academic_summary',
                staticmethod(counting)):
            for section in ('profile', 'units', 'semester', 'documents',
                            'textbooks', 'timetable', 'planner'):
                calls.clear()
                resp = self.bridge.get(ACADEMIC_URL.format(section=section))
                self.assertEqual(resp.status_code, 200, section)
                # Read-only: no fallback write-back from any projection.
                self.assertTrue(
                    all(c is False for c in calls), (section, calls))
                # No section may recompute the summary repeatedly
                # (units used to call it 3x per request).
                self.assertLessEqual(len(calls), 1, (section, calls))
        # The specific P2.1 regression: units computes exactly once.
        calls.clear()
        with mock.patch.object(
                StudentAcademicEnrollmentService,
                'get_student_academic_summary',
                staticmethod(counting)):
            resp = self.bridge.get(ACADEMIC_URL.format(section='units'))
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(len(calls), 1, calls)

    def test_retrieve_budget_header_is_applied_and_clamped(self):
        from pwanimate.retrieval.capabilities import service as svc

        captured = {}

        def fake_execute(self, capability, payload, user, **kwargs):
            captured['capability'] = capability
            captured['payload'] = payload
            return {
                'contract_version': '2.0',
                'capability': capability,
                'request_id': 'req:test-budget',
                'status': 'ok',
                'payload': {'documents': []},
                'provenance': {
                    'provider_id': 'provider:vasto',
                    'capability': capability,
                    'generated_at': '2026-01-01T00:00:00+00:00',
                },
            }

        with mock.patch.object(svc.SaraCapabilityService, 'execute',
                               fake_execute):
            resp = self.bridge.post(
                CAP_URL.format(cap='documents.retrieve'),
                {'query': 'vectors', 'mode': 'hybrid'},
                format='json',
                HTTP_X_EXECUTION_BUDGET_MS='999999',
            )
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(captured['capability'], 'documents.retrieve')
        # Clamped to the contract maximum; the header is the only budget
        # source because the capability envelope carried none.
        self.assertEqual(
            captured['payload']['budget']['deadline_ms'], 120_000)
