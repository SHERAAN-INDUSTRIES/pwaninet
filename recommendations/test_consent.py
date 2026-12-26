"""VREA-01 WP-0 tests — consent endpoints, fail-closed defaults, purge task,
and the safe topic taxonomy."""

import fnmatch
import json
from unittest.mock import patch

from django.test import Client, TestCase, override_settings

from recommendations import topic_lexicon
from recommendations.models import RecommendationConsent
from recommendations.services import consent as consent_service
from recommendations.tasks import purge_user_telemetry_records
from users.models import User

CONSENT_URL = '/api/v1/social/privacy/recommendations/'
POLICY = consent_service.CURRENT_POLICY_VERSION


class _FakeRedis:
    """Minimal Redis stand-in supporting scan_iter/delete for purge tests."""

    def __init__(self, store):
        self.store = store

    def scan_iter(self, match=None):
        return iter([k for k in self.store if fnmatch.fnmatch(k, match or '*')])

    def delete(self, key):
        return self.store.pop(key, None) is not None


class ConsentEndpointTests(TestCase):
    def setUp(self):
        self.client = Client()
        self.user = User.objects.create_user(
            username='consent_user', email='consent@example.com', password='pw')

    def _put(self, payload):
        return self.client.put(
            CONSENT_URL, data=json.dumps(payload), content_type='application/json')

    def test_get_requires_authentication(self):
        self.assertEqual(self.client.get(CONSENT_URL).status_code, 401)

    def test_put_requires_authentication(self):
        response = self._put({'telemetry': False})
        self.assertEqual(response.status_code, 401)

    def test_get_default_is_fail_closed(self):
        self.client.force_login(self.user)
        response = self.client.get(CONSENT_URL)
        self.assertEqual(response.status_code, 200)
        data = response.json()
        self.assertFalse(data['telemetry'])
        self.assertIsNone(data['consented_at'])
        self.assertIsNone(data['withdrawn_at'])
        self.assertEqual(data['policy_version'], POLICY)
        # GET must not persist a row — pending stays pending.
        self.assertFalse(
            RecommendationConsent.objects.filter(user=self.user).exists())

    def test_enable_requires_current_policy_version(self):
        self.client.force_login(self.user)
        for bad in ({'telemetry': True},
                    {'telemetry': True, 'policy_version': 'old-version'},
                    {'telemetry': True, 'policy_version': 123}):
            response = self._put(bad)
            self.assertEqual(response.status_code, 400, bad)
        self.assertFalse(consent_service.telemetry_allowed(self.user))

    def test_enable_records_explicit_consent(self):
        self.client.force_login(self.user)
        response = self._put({'telemetry': True, 'policy_version': POLICY})
        self.assertEqual(response.status_code, 200)
        data = response.json()
        self.assertTrue(data['telemetry'])
        self.assertIsNotNone(data['consented_at'])
        row = RecommendationConsent.objects.get(user=self.user)
        self.assertTrue(row.telemetry)
        self.assertEqual(row.policy_version, POLICY)
        self.assertTrue(consent_service.telemetry_allowed(self.user))

    def test_put_rejects_non_boolean_telemetry(self):
        self.client.force_login(self.user)
        for bad in ({'telemetry': 'yes'}, {'telemetry': 1}, {}, {'telemetry': None}):
            self.assertEqual(self._put(bad).status_code, 400, bad)

    def test_disable_rejects_unknown_policy_version(self):
        self.client.force_login(self.user)
        response = self._put({'telemetry': False, 'policy_version': 'bogus'})
        self.assertEqual(response.status_code, 400)

    def test_withdrawal_is_immediate_and_enqueues_purge(self):
        self.client.force_login(self.user)
        self._put({'telemetry': True, 'policy_version': POLICY})
        with patch('recommendations.tasks.purge_user_telemetry') as task:
            response = self._put({'telemetry': False})
        self.assertEqual(response.status_code, 200)
        data = response.json()
        self.assertFalse(data['telemetry'])
        self.assertIsNotNone(data['withdrawn_at'])
        # Ingest boundary denies immediately after withdrawal.
        self.assertFalse(consent_service.telemetry_allowed(self.user))
        task.delay.assert_called_once_with(self.user.pk)

    def test_disable_without_prior_consent_does_not_purge(self):
        self.client.force_login(self.user)
        with patch('recommendations.tasks.purge_user_telemetry') as task:
            response = self._put({'telemetry': False})
        self.assertEqual(response.status_code, 200)
        task.delay.assert_not_called()

    def test_reconsent_clears_withdrawal(self):
        self.client.force_login(self.user)
        self._put({'telemetry': True, 'policy_version': POLICY})
        self._put({'telemetry': False})
        self._put({'telemetry': True, 'policy_version': POLICY})
        row = RecommendationConsent.objects.get(user=self.user)
        self.assertTrue(row.telemetry)
        self.assertIsNone(row.withdrawn_at)
        self.assertTrue(consent_service.telemetry_allowed(self.user))

    @override_settings(RECS_CONSENT_DEFAULT_TELEMETRY=True)
    def test_configured_default_never_grants_collection(self):
        """Even with the D11 default flipped, no persisted row → no telemetry."""
        self.client.force_login(self.user)
        data = self.client.get(CONSENT_URL).json()
        self.assertTrue(data['telemetry'])  # displayed default only
        self.assertFalse(consent_service.telemetry_allowed(self.user))


class PurgeTaskTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user(
            username='purge_user', email='purge@example.com', password='pw')

    def test_purge_safe_without_telemetry_tables(self):
        """No WP-A/WP-B tables exist yet — task must complete cleanly."""
        store = {
            f'recs:session:{self.user.pk}:abc': '{}',
            f'recs:user:{self.user.pk}:top_authors': '{}',
            f'recs:consent:{self.user.pk}': '1',
            'recs:session:999999:other': '{}',   # another user's keys survive
            'unrelated:key': 'x',
        }
        fake = _FakeRedis(store)
        with patch('pwaninet.redis_client.get_redis_client', return_value=fake):
            result = purge_user_telemetry_records(self.user.pk)

        self.assertEqual(result['user_id'], self.user.pk)
        self.assertEqual(result['redis_keys_deleted'], 3)
        self.assertNotIn(f'recs:consent:{self.user.pk}', store)
        self.assertNotIn(f'recs:session:{self.user.pk}:abc', store)
        self.assertNotIn(f'recs:user:{self.user.pk}:top_authors', store)
        # Unrelated data untouched.
        self.assertIn('recs:session:999999:other', store)
        self.assertIn('unrelated:key', store)
        # Purge must not create or delete consent/control records.
        self.assertEqual(RecommendationConsent.objects.count(), 0)

    def test_purge_survives_redis_outage(self):
        with patch('pwaninet.redis_client.get_redis_client',
                   side_effect=ConnectionError('redis down')):
            result = purge_user_telemetry_records(self.user.pk)
        self.assertEqual(result['user_id'], self.user.pk)
        self.assertEqual(result['redis_keys_deleted'], 0)


class TaxonomyTests(TestCase):
    EXPECTED = {
        'academic', 'careers', 'events', 'sports', 'music', 'arts', 'food',
        'memes', 'technology', 'design', 'news', 'community',
        'entrepreneurship', 'films', 'other',
    }

    def test_canonical_vocabulary_matches_spec(self):
        self.assertEqual(set(topic_lexicon.CANONICAL_TOPICS), self.EXPECTED)
        self.assertEqual(len(topic_lexicon.CANONICAL_TOPICS), 15)

    def test_keywords_cover_exactly_the_vocabulary(self):
        self.assertEqual(set(topic_lexicon.TOPIC_KEYWORDS), self.EXPECTED)
        self.assertEqual(topic_lexicon.TOPIC_KEYWORDS['other'], ())

    def test_no_identity_attribute_terms(self):
        for topic, keywords in topic_lexicon.TOPIC_KEYWORDS.items():
            for keyword in keywords:
                lowered = keyword.lower()
                for banned in topic_lexicon.FORBIDDEN_IDENTITY_TERMS:
                    self.assertNotIn(
                        banned, lowered,
                        f'{topic!r} keyword {keyword!r} contains banned term {banned!r}')

    def test_taxonomy_topics_excludes_other(self):
        self.assertNotIn('other', topic_lexicon.taxonomy_topics())
        self.assertEqual(len(topic_lexicon.taxonomy_topics()), 14)
