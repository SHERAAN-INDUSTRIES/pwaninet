import json
from pathlib import Path

from django.test import SimpleTestCase

from vvl import hashing

FIXTURE = (Path(__file__).parent / 'fixtures' / 'canonical-hash-vectors.json')


class CanonicalHashVectorsTest(SimpleTestCase):
    """Every implementation MUST reproduce all five vectors (D-SCH-4)."""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.data = json.loads(FIXTURE.read_text())
        cls.by_id = {v['id']: v for v in cls.data['vectors']}

    def test_all_vectors_present(self):
        self.assertEqual(
            {'V-BASE', 'V-META', 'V-STRUCT', 'V-FILE', 'V-VOLATILE'},
            set(self.by_id))

    def test_expected_hashes_reproduced(self):
        for v in self.data['vectors']:
            doc = v['doc']
            computed = hashing.canonical_document_hash(doc)
            self.assertEqual(
                v['expected_canonical_document_hash'], computed,
                f"{v['id']} hash mismatch")

    def test_volatile_only_change_is_hash_neutral(self):
        base = self.by_id['V-BASE']['expected_canonical_document_hash']
        self.assertEqual(
            base, self.by_id['V-VOLATILE']['expected_canonical_document_hash'])

    def test_metadata_structural_file_changes_all_flip_hash(self):
        base = self.by_id['V-BASE']['expected_canonical_document_hash']
        for vid in ('V-META', 'V-STRUCT', 'V-FILE'):
            self.assertNotEqual(
                base, self.by_id[vid]['expected_canonical_document_hash'], vid)

    def test_element_content_hash_stable_for_unchanged_text(self):
        base = self.by_id['V-BASE']['doc']
        struct = self.by_id['V-STRUCT']['doc']
        # heading element unchanged -> identical content_hash
        self.assertEqual(
            base['elements'][0]['content_hash'],
            struct['elements'][0]['content_hash'])
        # changed paragraph -> different content_hash
        self.assertNotEqual(
            base['elements'][1]['content_hash'],
            struct['elements'][1]['content_hash'])


class HashRecipeUnitTest(SimpleTestCase):
    def test_strip_volatile_removes_exact_fields(self):
        doc = {'document': {'created_at': 'x', 'published_at': 'y',
                            'canonical_document_hash': 'z', 'title': 't'},
               'assets': [{'storage_key': 'k', 'asset_id': 'a'}]}
        stripped = hashing.strip_volatile(doc)
        self.assertNotIn('created_at', stripped['document'])
        self.assertNotIn('published_at', stripped['document'])
        self.assertNotIn('canonical_document_hash', stripped['document'])
        self.assertEqual('t', stripped['document']['title'])
        self.assertNotIn('storage_key', stripped['assets'][0])
        # original untouched
        self.assertIn('created_at', doc['document'])

    def test_source_files_hash_order_sensitive(self):
        a = hashing.source_files_hash(['sha256:' + 'a' * 64,
                                       'sha256:' + 'b' * 64])
        b = hashing.source_files_hash(['sha256:' + 'b' * 64,
                                       'sha256:' + 'a' * 64])
        self.assertNotEqual(a, b)
