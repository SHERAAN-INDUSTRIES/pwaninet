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


# Grant permissions that satisfy each delivery axis (WP-F2.4). WRITE and
# ADMIN imply both read and download; DOWNLOAD implies download only;
# READ implies read only. ``INSTITUTION`` grants never match (see
# ``_grant_subject_matches``), so they satisfy neither axis.
_READ_PERMISSIONS = frozenset({
    VvlAccessGrant.Permission.READ,
    VvlAccessGrant.Permission.WRITE,
    VvlAccessGrant.Permission.ADMIN,
})
_DOWNLOAD_PERMISSIONS = frozenset({
    VvlAccessGrant.Permission.DOWNLOAD,
    VvlAccessGrant.Permission.WRITE,
    VvlAccessGrant.Permission.ADMIN,
})


def _active_grants(document: VvlDocument, version, user,
                   permissions=None):
    if user is None or not getattr(user, 'is_authenticated', False):
        return []
    qs = VvlAccessGrant.objects.filter(document=document)
    now = timezone.now()
    return [
        g for g in qs
        if (permissions is None or g.permission in permissions)
        and (g.expires_at is None or g.expires_at > now)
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

    grants = _active_grants(document, version, user, _READ_PERMISSIONS)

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


def can_download(user, document: VvlDocument,
                 version: VvlDocumentVersion = None,
                 share_ref=None) -> AccessDecision:
    """Download decision (WP-F2.4) — independent of ``can_read``.

    Mirrors ``can_read``'s decision order but evaluates grants against
    ``_DOWNLOAD_PERMISSIONS``: a READ-only grant denies download, a
    DOWNLOAD grant allows it without implying inline read, and
    WRITE/ADMIN imply both. Visibility rules are identical: public
    (modulo the approved-publication gate applied by callers),
    unlisted via share_ref, restricted/private via grants only.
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

    grants = _active_grants(document, version, user, _DOWNLOAD_PERMISSIONS)

    if document.visibility == 'public':
        return AccessDecision(True, 'public')
    if grants:
        return AccessDecision(True, 'grant')
    if document.visibility == 'unlisted':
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


def indexing_eligible(version: VvlDocumentVersion) -> bool:
    """WP-F2.3: may this version enter the Spark index at all?

    Single Django-side predicate shared by ``events.ready_payload``,
    ``reconcile_ingestion`` and tests. It decides *index-worthyness*,
    never per-user readability — the WP-F2.1 allowlist remains the
    retrieval authorization boundary.

    Rules:

    - version must be ``READY`` and ``spark_eligible``;
    - document and version must not be ``DELETED``;
    - ``moderation_state`` ``QUARANTINED``/``REMOVED`` never indexes;
    - ``visibility='public'`` additionally requires
      ``moderation_state='approved'`` — the same approved-publication
      gate ``iter_retrievable_versions`` applies, so unapproved public
      content never reaches pgvector.

    Private/unlisted/restricted documents index regardless of review
    state: retrieval stays owner/grant-scoped through the allowlist.
    """
    doc = version.document
    if (doc.status == VvlDocument.LifecycleStatus.DELETED
            or version.status == VvlDocumentVersion.Status.DELETED):
        return False
    if (version.status != VvlDocumentVersion.Status.READY
            or not version.spark_eligible):
        return False
    if doc.moderation_state in (
            VvlDocument.ModerationState.QUARANTINED,
            VvlDocument.ModerationState.REMOVED):
        return False
    if (doc.visibility == 'public'
            and doc.moderation_state
            != VvlDocument.ModerationState.APPROVED):
        return False
    return True


def iter_retrievable_versions(user):
    """Yield ``(document, version)`` pairs Spark retrieval may expose to
    ``user`` (WP-F2.1).

    This is the Django-authoritative allowlist source for Spark's
    document-fragment retrieval. It is deliberately *stricter* than
    ``can_read`` in exactly two places, and never weaker:

    1. Only ``READY`` versions are yielded. ``can_read`` does not deny
       ``UNPUBLISHED``/``SUPERSEDED``/in-flight versions, but retrieval
       must never surface content whose publication lifecycle has moved
       past ready (de-indexing is asynchronous — WP-F2.2 — so the
       allowlist is the immediate-revocation boundary).
    2. ``visibility='public'`` additionally requires
       ``moderation_state='approved'``. ``can_read`` lets anyone read a
       public-but-unreviewed document, but the approved product policy
       admits public documents into retrieval only once publication
       approval is satisfied.

    Everything else defers to ``can_read``: owners, active read grants
    (expiry enforced), share_ref/unlisted, restricted, private,
    quarantined/removed moderation holds and deleted documents/versions
    all behave exactly as the read policy dictates. Ownerless private
    documents therefore yield nothing.
    """
    docs = (VvlDocument.objects
            .exclude(status=VvlDocument.LifecycleStatus.DELETED)
            .prefetch_related('versions')
            .order_by('pk'))
    for document in docs:
        public_gate = (
            document.visibility == 'public'
            and document.moderation_state
            != VvlDocument.ModerationState.APPROVED)
        for version in document.versions.all():
            if version.status != VvlDocumentVersion.Status.READY:
                continue
            if public_gate:
                continue
            if can_read(user, document, version).deny:
                continue
            yield document, version


# ---------------------------------------------------------------------------
# Grant management (WP-F2.6)
# ---------------------------------------------------------------------------

# Permission implication for grant management. Mirrors the delivery axes:
# WRITE and ADMIN satisfy read+download; ADMIN is the delegation ceiling.
_PERMISSION_IMPLIED = {
    VvlAccessGrant.Permission.READ: frozenset({
        VvlAccessGrant.Permission.READ}),
    VvlAccessGrant.Permission.DOWNLOAD: frozenset({
        VvlAccessGrant.Permission.DOWNLOAD}),
    VvlAccessGrant.Permission.WRITE: frozenset({
        VvlAccessGrant.Permission.READ,
        VvlAccessGrant.Permission.DOWNLOAD,
        VvlAccessGrant.Permission.WRITE}),
    VvlAccessGrant.Permission.ADMIN: frozenset({
        VvlAccessGrant.Permission.READ,
        VvlAccessGrant.Permission.DOWNLOAD,
        VvlAccessGrant.Permission.WRITE,
        VvlAccessGrant.Permission.ADMIN}),
}

# Non-owner grant managers (active ADMIN grantees) may delegate every
# permission *except* ADMIN — an administrator cannot mint new
# administrators. Owners face no ceiling.
_DELEGABLE_BY_ADMIN = frozenset({
    VvlAccessGrant.Permission.READ.value,
    VvlAccessGrant.Permission.DOWNLOAD.value,
    VvlAccessGrant.Permission.WRITE.value,
})


def effective_permissions(user, document: VvlDocument,
                          version: VvlDocumentVersion = None) -> frozenset:
    """Set of ``VvlAccessGrant.Permission`` values ``user`` effectively
    holds on ``document`` (WP-F2.6 grant-management ceiling).

    The owner holds everything. Otherwise the union of active grants'
    implied permission sets is returned — the same grants
    ``_active_grants`` would match, expanded through
    ``_PERMISSION_IMPLIED``. This is a *delegation* ceiling, not a
    delivery decision: ``can_read``/``can_download`` remain the read and
    download authorities.
    """
    if user is None or not getattr(user, 'is_authenticated', False):
        return frozenset()
    if (document.owner_id is not None
            and user.pk == document.owner_id):
        return frozenset(p.value
                         for p in VvlAccessGrant.Permission)
    held = set()
    for grant in _active_grants(document, version, user):
        held |= _PERMISSION_IMPLIED.get(grant.permission, frozenset())
    # Normalize to plain permission values (strings) — callers compare
    # against request payloads, not TextChoices members.
    return frozenset(p.value for p in held)


def grantable_permissions(user, document: VvlDocument,
                          version: VvlDocumentVersion = None) -> frozenset:
    """Permissions ``user`` may delegate on ``document``.

    Owner → all four. Active ADMIN grantee → all except ADMIN (cannot
    propagate administrator status). Anyone else → empty.
    """
    held = effective_permissions(user, document, version)
    if ('admin' in held
            and document.owner_id is not None
            and getattr(user, 'pk', None) == document.owner_id):
        return frozenset(p.value for p in VvlAccessGrant.Permission)
    if 'admin' in held:
        return frozenset(_DELEGABLE_BY_ADMIN)
    return frozenset()


def can_manage_grants(user, document: VvlDocument) -> bool:
    """Owner or active ADMIN grantee may list/create/revoke grants."""
    return bool(grantable_permissions(user, document))
