"""VvlAccessPolicy — computed authorization for VVL documents.

Base policy is computed from document visibility + ownership + moderation;
``VvlAccessGrant`` rows are exceptions. Spark never calls this directly —
capability execution runs *as the delegated user* through this policy
(contract §5 / security/01 §3).

Decision order (first match wins):
1. Deleted document/version            → deny
2. Owner                              → allow (unless deleted/removed)
3. visibility=public + approved        → allow read
4. visibility=unlisted                 → allow only via share_ref possession
   or an explicit grant (security/01 §1: "readable only via direct
   link/share_ref" for anonymous AND authenticated users alike)
5. visibility=restricted               → grants only (institutional
   entitlement deferred to Phase-5 taxonomy)
6. visibility=private                  → owner or explicit grant only
7. moderation_state=removed/quarantined→ deny non-owner

Grant subject resolution (F-02):
- ``user``        → ``subject_id == user.pk``
- ``group``       → ``subject_id`` is a ``django.contrib.auth.Group`` pk;
                    matches only real group membership
- ``institution`` → NEVER matches. Institutional entitlement derives from
  the VVL taxonomy (security/01 §2), which does not exist until Phase-5;
  resolving it would require importing legacy ``documents`` models,
  violating the VVL domain boundary. Such grants fail closed.
"""

import secrets
from dataclasses import dataclass

from django.utils import timezone

from .models import VvlAccessGrant, VvlDocument, VvlDocumentVersion


@dataclass(frozen=True)
class AccessDecision:
    allowed: bool
    reason: str

    @property
    def deny(self) -> bool:
        return not self.allowed


def _grant_subject_matches(grant: VvlAccessGrant, user) -> bool:
    """True only when the grant's subject legitimately applies to ``user``."""
    kind = grant.subject_kind
    if kind == VvlAccessGrant.SubjectKind.USER:
        return bool(getattr(user, 'is_authenticated', False)
                    and user.pk == grant.subject_id)
    if kind == VvlAccessGrant.SubjectKind.GROUP:
        if not getattr(user, 'is_authenticated', False):
            return False
        groups = getattr(user, 'groups', None)
        if groups is None:
            return False
        return groups.filter(pk=grant.subject_id).exists()
    # INSTITUTION (and any future kind): fail closed until real membership
    # resolution exists — never treat as a wildcard.
    return False


def _active_grants(document: VvlDocument, version, user):
    if user is None or not getattr(user, 'is_authenticated', False):
        return []
    qs = VvlAccessGrant.objects.filter(document=document)
    now = timezone.now()
    return [
        g for g in qs
        if (g.expires_at is None or g.expires_at > now)
        and (g.version_id is None or g.version_id == (version.pk if version else None))
        and _grant_subject_matches(g, user)
    ]


def share_ref_matches(document: VvlDocument, share_ref) -> bool:
    """Constant-time-ish check that ``share_ref`` is the document's share ref.

    ``share_ref`` may arrive as a UUID or its string form; both are
    normalized before comparison. Missing/empty never matches.
    """
    if not share_ref or document.share_ref is None:
        return False
    try:
        presented = str(share_ref).strip().lower()
    except Exception:  # noqa: BLE001
        return False
    expected = str(document.share_ref).lower()
    return secrets.compare_digest(presented, expected)


def can_read(user, document: VvlDocument,
             version: VvlDocumentVersion = None,
             share_ref=None) -> AccessDecision:
    """Read decision for ``user`` (may be AnonymousUser/None).

    ``share_ref`` is the optional share-reference credential presented by
    the caller (e.g. a ``documents.resolve`` ``by=share_ref`` target). It is
    the ONLY non-identity path to ``unlisted`` documents.
    """
    if document.status == VvlDocument.LifecycleStatus.DELETED:
        return AccessDecision(False, 'document_deleted')
    if version is not None and version.status in (
            VvlDocumentVersion.Status.DELETED,
            VvlDocumentVersion.Status.REVOKED):
        return AccessDecision(False, 'version_unavailable')

    is_owner = (
        user is not None and getattr(user, 'is_authenticated', False)
        and document.owner_id is not None and user.pk == document.owner_id)

    if is_owner:
        return AccessDecision(True, 'owner')

    if document.moderation_state in (
            VvlDocument.ModerationState.REMOVED,
            VvlDocument.ModerationState.QUARANTINED):
        return AccessDecision(False, 'moderation_hold')

    grants = _active_grants(document, version, user)

    if document.visibility == 'public':
        return AccessDecision(True, 'public')
    if grants:
        return AccessDecision(True, 'grant')
    if document.visibility == 'unlisted':
        # security/01 §1: unlisted = read via share_ref only, for everyone.
        # Ordinary authentication is NOT sufficient — document IDs are
        # sequential and enumerable.
        if share_ref_matches(document, share_ref):
            return AccessDecision(True, 'share_ref')
        return AccessDecision(False, 'share_ref_required')
    if document.visibility == 'restricted':
        return AccessDecision(False, 'restricted_no_grant')
    return AccessDecision(False, 'private')


def can_index(user, version: VvlDocumentVersion) -> bool:
    """Service-scoped indexer predicate (ADR-015): reads only
    ``spark_eligible`` versions; never impersonates a user."""
    return bool(version.spark_eligible
                and version.status == VvlDocumentVersion.Status.READY)
