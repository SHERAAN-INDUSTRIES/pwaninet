"""RAG-I03 cache identity: structured keys, scopes, epochs.

Mirrors the Spark ``@spark/retrieval`` contract snapshot
(``rag-i03-snapshot-1``). Keys are ``i03:{layer}:{sha256}`` over a
canonical encoding of (scope, capability, params_hash, source_version) —
collision-free by construction and safe as Redis key material.

Scopes are dicts::

    {"kind": "run",        "run_id": "run:..."}
    {"kind": "session",    "session_id": "sess:...", "principal_id": "principal:..."}
    {"kind": "principal",  "application_id": "app:...", "principal_id": "principal:..."}
    {"kind": "catalogue",  "provider_id": "provider:..."}

Layer binding is enforced: L1→run, L2→session, L3→principal, L4→catalogue.
Catalogue scope rejects any principal/session fields so private data can
never leak into globally reusable keys.
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from typing import Any, Dict, Optional, Tuple

LAYERS = ("L1", "L2", "L3", "L4")
LAYER_SCOPE_KIND = {"L1": "run", "L2": "session", "L3": "principal", "L4": "catalogue"}

# Capabilities whose payloads are private by definition — barred from L4.
PRIVATE_CAPABILITIES = frozenset({
    "documents.retrieve",
    "documents.discover",
    "app.timetable",
    "app.units",
    "app.enrolled_units",
    "app.semester",
    "app.planner",
    "app.progress",
    "embed.query",
    "memory.recall",
    "academic.progress",
    "academic.concepts",
})


class CacheKeyError(ValueError):
    """Raised when a cache key/scope violates the contract."""


@dataclass(frozen=True)
class CacheKey:
    layer: str
    scope: Dict[str, Any]
    capability: str
    params_hash: str
    source_version: str

    def digest_input(self) -> str:
        return canonical_json({
            "layer": self.layer,
            "scope": self.scope,
            "capability": self.capability,
            "params_hash": self.params_hash,
            "source_version": self.source_version,
        })

    def serialize(self) -> str:
        return f"i03:{self.layer}:{sha256_hex(self.digest_input())}"


def canonical_json(value: Any) -> str:
    """Deterministic JSON: sorted keys, no whitespace."""
    return json.dumps(value, sort_keys=True, separators=(",", ":"), default=str)


def sha256_hex(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def hash_params(params: Any) -> str:
    """sha256 of canonical request params. Callers must strip volatile
    fields (timestamps, request ids) before hashing."""
    return sha256_hex(canonical_json(params if params is not None else None))


def _validate_scope(scope: Dict[str, Any]) -> None:
    if not isinstance(scope, dict):
        raise CacheKeyError("scope must be a dict")
    kind = scope.get("kind")
    if kind == "run":
        if not scope.get("run_id"):
            raise CacheKeyError("run scope requires run_id")
    elif kind == "session":
        if not scope.get("session_id") or not scope.get("principal_id"):
            raise CacheKeyError("session scope requires session_id and principal_id")
    elif kind == "principal":
        if not scope.get("principal_id") or not scope.get("application_id"):
            raise CacheKeyError("principal scope requires principal_id and application_id")
    elif kind == "catalogue":
        # Isolation by construction: no principal-identifying fields.
        forbidden = {"principal_id", "session_id", "run_id", "user_id"}
        leaked = forbidden & set(scope.keys())
        if leaked:
            raise CacheKeyError(f"catalogue scope must not contain {sorted(leaked)}")
        if not scope.get("provider_id"):
            raise CacheKeyError("catalogue scope requires provider_id")
    else:
        raise CacheKeyError(f"unknown scope kind: {kind!r}")


def build_key(
    layer: str,
    scope: Dict[str, Any],
    capability: str,
    params: Any = None,
    source_version: str = "rev:0",
) -> CacheKey:
    """Build + validate a structured cache key."""
    if layer not in LAYERS:
        raise CacheKeyError(f"unknown layer: {layer!r}")
    if LAYER_SCOPE_KIND[layer] != scope.get("kind"):
        raise CacheKeyError(
            f"layer {layer} requires scope kind {LAYER_SCOPE_KIND[layer]!r}, "
            f"got {scope.get('kind')!r}"
        )
    if not capability or "." not in capability:
        raise CacheKeyError("capability must be dotted lowercase (e.g. app.timetable)")
    _validate_scope(scope)
    return CacheKey(
        layer=layer,
        scope=dict(scope),
        capability=capability,
        params_hash=hash_params(params),
        source_version=str(source_version)[:256] or "rev:0",
    )


def source_version(
    *,
    data_revision: Any = None,
    document_version: Any = None,
    index_version: Any = None,
    permission_revision: Any = None,
    consent_revision: Any = None,
    embedding_model_revision: Any = None,
) -> str:
    """Structured revision tuple — `rev:7+docv:3+idxv:idx_9+model:e5@r1`."""
    segs = []
    if data_revision is not None:
        segs.append(f"rev:{data_revision}")
    if document_version is not None:
        segs.append(f"docv:{document_version}")
    if index_version is not None:
        segs.append(f"idxv:{index_version}")
    if permission_revision is not None:
        segs.append(f"perm:{permission_revision}")
    if consent_revision is not None:
        segs.append(f"consent:{consent_revision}")
    if embedding_model_revision is not None:
        segs.append(f"model:{embedding_model_revision}")
    return "+".join(segs) if segs else "rev:0"


# ------------------------------------------------------------------
# Epochs — the invalidation mechanism that works on key/value stores.
#
# Every cached_read captures the epochs of the scopes it depends on and
# stores them inside the entry. Reads and writes both re-validate epochs:
# a bump orphans all dependent entries without needing key enumeration.
# TTL remains only a backstop.
# ------------------------------------------------------------------

def epoch_key(kind: str, ident: str) -> str:
    return f"i03:epoch:{kind}:{ident}"


def default_epoch_scopes(scope: Dict[str, Any]) -> Tuple[Tuple[str, str], ...]:
    """Epoch identities implied by a scope, plus the global epoch."""
    scopes = [("global", "all")]
    kind = scope.get("kind")
    if kind == "run" and scope.get("run_id"):
        scopes.append(("run", str(scope["run_id"])))
    elif kind == "session":
        if scope.get("principal_id"):
            scopes.append(("principal", str(scope["principal_id"])))
        if scope.get("session_id"):
            scopes.append(("session", str(scope["session_id"])))
    elif kind == "principal" and scope.get("principal_id"):
        scopes.append(("principal", str(scope["principal_id"])))
    return tuple(scopes)
