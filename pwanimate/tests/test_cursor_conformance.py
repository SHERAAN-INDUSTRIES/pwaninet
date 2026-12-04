"""
SP-RI04-A — cross-language cursor conformance (Python side).

Verifies the shared fixture corpus at
``pwanimate/tests/fixtures/cursor_cases.json`` — a mirror of
``packages/contracts/fixtures/cursor/cases.json`` in the Spark repo,
which contains tokens minted by BOTH the TypeScript reference
(``mintCursorToken``) and this implementation (``cursors.mint_cursor``).

Canonical verdicts: ok | cursor_expired | forbidden | invalid_cursor.
"""

import json
import os

from django.test import SimpleTestCase, override_settings

from pwanimate.retrieval.hybrid import cursors

FIXTURE_PATH = os.path.join(os.path.dirname(__file__), 'fixtures',
                            'cursor_cases.json')


def _py_verdict(exc_or_none) -> str:
    if exc_or_none is None:
        return 'ok'
    return exc_or_none.code


@override_settings(SECRET_KEY='sara-cursor-conformance-secret')
class CursorConformanceTestCase(SimpleTestCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        with open(FIXTURE_PATH, encoding='utf-8') as fh:
            cls.fixture = json.load(fh)
        assert cls.fixture['secret'] == 'sara-cursor-conformance-secret'

    def test_corpus_covers_both_minting_languages(self):
        minted = {c['minted_by'] for c in self.fixture['cases']}
        self.assertEqual(minted, {'python', 'typescript'})
        self.assertGreaterEqual(len(self.fixture['cases']), 10)

    def test_all_cases(self):
        for case in self.fixture['cases']:
            with self.subTest(case=case['name']):
                err = None
                payload = None
                try:
                    payload = cursors.verify_cursor(
                        case['token'], kind=case['kind'],
                        expected=case['expected'])
                except cursors.CursorError as exc:
                    err = exc
                self.assertEqual(_py_verdict(err), case['verdict'])
                if case['verdict'] == 'ok':
                    self.assertIsNotNone(payload)
                    self.assertIn('state', payload)
                    self.assertIn('binding', payload)
