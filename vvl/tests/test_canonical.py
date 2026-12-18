import json
from pathlib import Path

from django.test import SimpleTestCase

from vvl import canonical, hashing
from vvl.canonical import assert_canonical, check_normative_rules, validate_canonical

FIXTURE = (Path(__file__).parent / 'fixtures' / 'canonical-hash-vectors.json')


def _base_doc():
    data = json.loads(FIXTURE.read_text())
    return data['vectors'][0]['doc']


class CanonicalSchemaValidationTest(SimpleTestCase):
    def test_vector_doc_passes_json_schema(self):
        errors = validate_canonical(_base_doc())
        self.assertEqual([], [f'{list(e.path)}: {e.message}' for e in errors])

    def test_assert_canonical_accepts_valid(self):
        assert_canonical(_base_doc())  # no raise

    def test_missing_required_field_fails(self):
        doc = _base_doc()
        del doc['elements']
        self.assertTrue(validate_canonical(doc))

    def test_invalid_enum_fails(self):
        doc = _base_doc()
        doc['elements'][0]['provenance']['source_kind'] = 'bogus_kind'
        self.assertTrue(validate_canonical(doc))

    def test_normative_rules_clean_on_vector(self):
        self.assertEqual([], check_normative_rules(_base_doc()))

    def test_normative_duplicate_reading_order_flagged(self):
        doc = _base_doc()
        doc['elements'][1]['reading_order'] = doc['elements'][0]['reading_order']
        self.assertTrue(any('reading_order' in v
                            for v in check_normative_rules(doc)))

    def test_normative_bad_element_hash_flagged(self):
        doc = _base_doc()
        doc['elements'][0]['content_hash'] = 'sha256:' + '0' * 64
        self.assertTrue(any('content_hash' in v
                            for v in check_normative_rules(doc)))

    def test_equation_uncertainty_note_required(self):
        doc = _base_doc()
        eq = dict(doc['elements'][0])
        eq.update({
            'element_id': 'el:vvl.1.000009', 'element_type': 'equation',
            'text': 'x=1',
            'provenance': {**doc['elements'][0]['provenance'],
                           'source_kind': 'formula_recon',
                           'extraction_method': 'formula_reconstruction',
                           'extraction_quality': 'reconstructed'},
            'content_hash': hashing.element_content_hash('x=1'),
        })
        doc['elements'].append(eq)
        violations = check_normative_rules(doc)
        self.assertTrue(any('uncertainty_note' in v for v in violations))
        eq['uncertainty_note'] = 'reconstructed'
        self.assertFalse(any('uncertainty_note' in v
                             for v in check_normative_rules(doc)))
