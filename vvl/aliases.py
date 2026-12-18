"""Permanent alias resolution (D-PROV-1a, ADR-013).

``doc:vasto.*`` / ``docver:vasto.*`` / legacy share IDs resolve to canonical
VVL IDs through immutable ``VvlAliasMapping`` rows. Resolution NEVER bypasses
``VvlAccessPolicy`` — callers must still authorize the resolved document.

Collision-fatal: creating an alias for an already-mapped value raises.
Every resolution is audit-logged.
"""

import logging

from django.db import IntegrityError, transaction

from .models import VvlAliasMapping

logger = logging.getLogger(__name__)


class AliasError(Exception):
    pass


class AliasCollision(AliasError):
    pass


def register_alias(alias_kind: str, alias_value: str, document, version=None,
                   audit_note: str = '') -> VvlAliasMapping:
    """Create an immutable alias. Fails on collision."""
    try:
        with transaction.atomic():
            return VvlAliasMapping.objects.create(
                alias_kind=alias_kind, alias_value=alias_value,
                document=document, version=version, audit_note=audit_note)
    except IntegrityError as exc:
        raise AliasCollision(
            f'alias collision: {alias_kind}:{alias_value}') from exc


def resolve(alias_value: str):
    """Resolve an alias value to its (document, version) or None.

    Accepts raw alias strings (``doc:vasto.<pk>``, share UUIDs, etc.).
    Returns ``(VvlDocument, VvlDocumentVersion|None)`` — caller MUST still
    run access checks.
    """
    mapping = (VvlAliasMapping.objects
               .select_related('document', 'version')
               .filter(alias_value=alias_value)
               .order_by('id')
               .first())
    if mapping is None:
        return None
    logger.info('vvl alias resolved alias=%s -> doc=%s ver=%s',
                alias_value, mapping.document_id, mapping.version_id)
    return mapping.document, mapping.version


def resolve_or_none(alias_value: str):
    return resolve(alias_value)
