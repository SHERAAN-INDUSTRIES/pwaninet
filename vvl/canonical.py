"""Canonical schema validation for vvl-canonical/1.0.

Loads the packaged JSON Schema artifact and validates canonical
documents. Also enforces the normative rules JSON Schema cannot express
(enum discipline is covered by the schema; reading_order/section_id
derivation rules are checked here).
"""

import json
from functools import lru_cache
from pathlib import Path

import jsonschema

SCHEMA_DIR = Path(__file__).resolve().parent / 'schemas'
CANONICAL_SCHEMA_VERSION = 'vvl-canonical/1.0'


@lru_cache(maxsize=None)
def _load_schema(name: str) -> dict:
    return json.loads((SCHEMA_DIR / name).read_text(encoding='utf-8'))


def canonical_schema() -> dict:
    return _load_schema('vvl-canonical-1.0.schema.json')


def events_schema() -> dict:
    return _load_schema('vvl-events-1.0.schema.json')


def validate_canonical(document: dict) -> list:
    """Return list of validation errors ([] = valid)."""
    validator = jsonschema.Draft202012Validator(canonical_schema())
    return sorted(validator.iter_errors(document), key=lambda e: list(e.path))


def assert_canonical(document: dict) -> None:
    errors = validate_canonical(document)
    if errors:
        raise ValueError(
            'canonical document failed vvl-canonical/1.0 validation: '
            + '; '.join(f'{".".join(map(str, e.path))}: {e.message}'
                        for e in errors[:10]))


def check_normative_rules(document: dict) -> list:
    """Rules from schema doc §10 not expressible in JSON Schema.

    Returns list of violation strings ([] = compliant).
    """
    violations = []
    elements = document.get('elements') or []

    orders = [e.get('reading_order') for e in elements]
    if len(orders) != len(set(orders)):
        violations.append('reading_order values must be unique')

    for el in elements:
        if el.get('page_end') is not None and el.get('page_end') == el.get('page_number'):
            violations.append(
                f"element {el.get('element_id')}: single-page element must use page_end=null")
        prov = el.get('provenance') or {}
        if (prov.get('extraction_quality') in ('reconstructed', 'uncertain')
                and el.get('element_type') == 'equation'
                and not el.get('uncertainty_note')):
            violations.append(
                f"element {el.get('element_id')}: reconstructed/uncertain equation "
                'requires uncertainty_note')
        ch = el.get('content_hash')
        if ch and ch != element_hash(el.get('text', '')):
            violations.append(
                f"element {el.get('element_id')}: content_hash does not match text")

    sections = {s.get('section_id'): s for s in document.get('sections') or []}
    for el in elements:
        sid = el.get('section_id')
        if sid and sid not in sections:
            violations.append(
                f"element {el.get('element_id')}: section_id {sid} not in sections tree")

    return violations


def element_hash(text: str) -> str:
    from .hashing import element_content_hash
    return element_content_hash(text)
