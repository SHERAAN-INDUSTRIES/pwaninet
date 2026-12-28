"""Stage S9 — classification foundation.

Persists S8 metadata candidates as ``VvlMetadataAssertion`` rows with
``verification_status='unverified'``. Inferred values NEVER become
verified institutional information — verification is a separate,
explicit act (moderation/API, Phase 5+).

Idempotent: re-running the stage for the same version replaces that
version's *unverified* assertions (verified/rejected rows are human
decisions and are never touched).
"""

from ..models import VvlMetadataAssertion


def persist_assertions(version, candidates: list) -> dict:
    """Write candidates for ``version``; returns stats.

    - Skips candidates identical (field+value+source) to an existing
      unverified assertion on this version.
- Deletes stale *unverified* assertions for this version whose
      (field,value,source) is no longer produced — keeps the assertion
      set reproducible per run.
    - Never modifies verified/rejected rows.
    """
    document = version.document
    wanted = {(c['field'], c['value'], c['source']) for c in candidates}

    existing_unverified = list(
        VvlMetadataAssertion.objects.filter(
            version=version,
            verification_status=VvlMetadataAssertion
            .VerificationStatus.UNVERIFIED))
    existing_keys = {(a.field, a.value, a.source) for a in existing_unverified}

    created = 0
    for c in candidates:
        key = (c['field'], c['value'], c['source'])
        if key in existing_keys:
            continue
        VvlMetadataAssertion.objects.create(
            document=document, version=version,
            field=c['field'], value=c['value'],
            source=c.get('source', ''),
            confidence=c.get('confidence'),
            verification_status=VvlMetadataAssertion
            .VerificationStatus.UNVERIFIED)
        created += 1

    removed = 0
    for a in existing_unverified:
        if (a.field, a.value, a.source) not in wanted:
            a.delete()
            removed += 1

    return {'candidates': len(candidates), 'created': created,
            'removed': removed}
