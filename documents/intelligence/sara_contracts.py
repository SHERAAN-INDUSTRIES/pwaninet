"""SARA contract 2.0 serializers for Vasto document intelligence (SARA-C02).

Maps RAG-I01 persistence (Document / DocumentVersion / DocumentChunk /
DocumentCoverageManifest) onto the canonical @spark/contracts wire shapes.
Pure functions over model instances — no DB queries beyond the attributes
already loaded; callers control authorization BEFORE calling these (the
serializers never grant access, they only describe data the caller may see).

ID conventions (provider-independent opaque ids):
    provider:vasto            application: app:vasto
    doc:vasto.<document.pk>   docver:vasto.<version.pk>
    idxver:vasto.<n>          (n = index generation; 0 = legacy/live)
    ev:vasto.<chunk.pk>       cit:vasto.<share>.<iv>.<chunk_index>
    sec:vasto.<normalized section path>

Span convention: chunk ``metadata.source_spans`` entries are element-relative
({element_index, char_start, char_end}); the contract SourceSpan coordinate
space is "extracted text of the page/section scope identified by
page_number + section_path". The adapter emits one unicode_codepoints span
covering the chunk's delivered content (start=0, end=len(content)) — exact,
verifiable via content_hash, and never claims document-absolute offsets the
pipeline does not store.

Legacy coverage: index_version 0 has no manifest. ``coverage_report_for``
returns ``None`` for it — callers MUST surface coverage_state "unknown" and
MUST NOT infer completeness from chunk counts (RAG-R04 finding: chunk-count
reconciliation is not coverage proof).
"""

from __future__ import annotations

import hashlib
from typing import Any, Dict, List, Optional

CONTRACT_VERSION = "2.0"
PROVIDER_ID = "provider:vasto"
APPLICATION_ID = "app:vasto"
PIPELINE_REVISION_FALLBACK = "rag-i01"

# Vasto manifest states -> contract ManifestState.
_MANIFEST_STATE_MAP = {
    "staging": "pending",
    "extracting": "extracting",
    "chunking": "chunking",
    "embedding": "indexing",
    "reconciling": "indexing",
    "validating": "indexing",
    "published": "complete",
    "complete_with_gaps": "complete_with_gaps",
    "failed": "failed",
    "superseded": "superseded",
}

# Vasto element/chunk source_kind -> (origin, extraction_method).
_SOURCE_KIND_MAP = {
    "native_text": ("extracted_source", "native_parser"),
    "table_struct": ("extracted_source", "table_extraction"),
    "ocr": ("ocr_derived", "ocr_engine"),
    "vlm": ("ocr_derived", "vlm_inspection"),
    "formula_recon": ("reconstructed_math", "formula_reconstruction"),
    "student_provided": ("student_provided", "student_input"),
    "unknown": ("extracted_source", "native_parser"),
}


def document_id(document) -> str:
    return f"doc:vasto.{document.pk}"


def share_ref(document) -> str:
    return str(document.share_id)


def document_version_id(document_version) -> str:
    return f"docver:vasto.{document_version.pk}"


def index_version_id(index_version: int) -> str:
    return f"idxver:vasto.{index_version}"


def evidence_id(chunk) -> str:
    return f"ev:vasto.{chunk.pk}"


def citation_id(chunk) -> str:
    meta = chunk.metadata or {}
    return (
        f"cit:vasto.{chunk.document.share_id}."
        f"{chunk.index_version}.{chunk.chunk_index}"
    )


def section_id(section_path: str) -> str:
    return f"sec:vasto.{section_path}"


# ---------------------------------------------------------------------------
# DocumentReference
# ---------------------------------------------------------------------------


def document_reference(document_version, index_version: int,
                       coverage_state: str) -> Dict[str, Any]:
    """Serialize a DocumentVersion pin as a contract DocumentReference."""
    doc = document_version.document
    return {
        "document_id": document_id(doc),
        "share_ref": share_ref(doc),
        "title": doc.title,
        "provider_id": PROVIDER_ID,
        "document_version_id": document_version_id(document_version),
        "version_number": document_version.version_number,
        "index_version_id": index_version_id(index_version),
        "coverage_state": coverage_state,
    }


def coverage_state_for(document_version, index_version: Optional[int] = None) -> str:
    """Live coverage state for a version; 'unknown' for legacy index 0."""
    from pwanimate.services import coverage as coverage_svc

    iv = index_version if index_version is not None else coverage_svc.live_index_version(document_version)
    if iv == 0:
        return "unknown"
    manifest = (
        document_version.coverage_manifests.filter(index_version=iv)
        .order_by("-id")
        .first()
    )
    if manifest is None:
        return "unknown"
    return _MANIFEST_STATE_MAP.get(manifest.state, "unknown")


# ---------------------------------------------------------------------------
# CoverageReport
# ---------------------------------------------------------------------------


def _page_outcomes(manifest) -> List[Dict[str, Any]]:
    """Mutually exclusive outcome per page 1..expected_pages.

    failed > blank > extracted > pending. OCR/scanned are attributes, not
    outcomes. Pages with no recorded evidence become 'pending' — the
    extraction_snapshot is bounded, so absence is not proof of extraction.
    """
    expected = manifest.expected_pages
    if expected is None:
        return []

    failed = {
        int(f["page"]): str(f.get("error") or "extraction_failed")
        for f in (manifest.failed_pages or [])
        if isinstance(f, dict) and f.get("page") is not None
    }
    blank = {int(p) for p in (manifest.blank_pages or [])}
    ocr_pages = {
        int(e["page"])
        for e in (manifest.ocr_pages or [])
        if isinstance(e, dict) and e.get("page") is not None
    }

    # Element page numbers from the bounded snapshot give the extracted set.
    extracted: Dict[int, int] = {}
    snapshot = manifest.extraction_snapshot or {}
    for el in snapshot.get("elements") or []:
        loc = el.get("location") or {}
        pg = loc.get("page_number")
        if isinstance(pg, int):
            extracted[pg] = extracted.get(pg, 0) + 1
    # OCR'd pages count as extracted even when elements lack page locs.
    for pg in ocr_pages:
        extracted.setdefault(pg, 0)

    outcomes: List[Dict[str, Any]] = []
    for page in range(1, expected + 1):
        if page in failed:
            outcomes.append({"outcome": "failed", "page": page,
                             "error": failed[page][:300]})
        elif page in blank:
            outcomes.append({"outcome": "blank", "page": page})
        elif page in extracted:
            outcomes.append({"outcome": "extracted", "page": page,
                             "elements": extracted.get(page, 0)})
        else:
            outcomes.append({"outcome": "pending", "page": page})
    return outcomes


def coverage_report(manifest) -> Optional[Dict[str, Any]]:
    """Serialize a DocumentCoverageManifest as a contract CoverageReport.

    Returns None for legacy index_version 0 manifests (unknown coverage —
    never inferred from chunk counts).
    """
    if manifest is None or getattr(manifest, "index_version", 0) == 0:
        return None

    pages = _page_outcomes(manifest)
    has_unresolved = any(p["outcome"] in ("failed", "pending") for p in pages)
    extraction_complete = (
        manifest.expected_pages is not None
        and not has_unresolved
        and manifest.state in ("published", "complete_with_gaps", "superseded")
    )

    failed_embeddings = [
        {
            "chunk_ref": f"chk:{manifest.index_version}:{e.get('chunk_index', i)}",
            "error": str(e.get("error", "embedding_failed"))[:300],
        }
        for i, e in enumerate(manifest.failed_embeddings or [])
        if isinstance(e, dict)
    ]
    unsupported = []
    for u in manifest.unsupported_regions or []:
        if not isinstance(u, dict):
            continue
        entry: Dict[str, Any] = {
            "kind": str(u.get("element_type") or u.get("kind") or "unsupported")[:100],
        }
        if u.get("page") is not None:
            entry["page"] = int(u["page"])
        if u.get("reason"):
            entry["detail"] = str(u["reason"])[:300]
        unsupported.append(entry)

    prev_iv = getattr(manifest, "previous_index_version", None)
    report: Dict[str, Any] = {
        "contract_version": CONTRACT_VERSION,
        "document_id": document_id(manifest.document_version.document),
        "document_version_id": document_version_id(manifest.document_version),
        "index_version_id": index_version_id(manifest.index_version),
        "pipeline_revision": manifest.pipeline_version or PIPELINE_REVISION_FALLBACK,
        "state": _MANIFEST_STATE_MAP.get(manifest.state, "unknown"),
        "pages": pages,
        "extracted_elements": manifest.extracted_elements or 0,
        "uncertain_regions": [
            {
                "page": int(u["page"]),
                "reason": str(u.get("reason") or "uncertain")[:300],
                **({"bbox": u["bbox"]} if isinstance(u.get("bbox"), dict) else {}),
            }
            for u in (manifest.uncertain_regions or [])
            if isinstance(u, dict) and u.get("page") is not None
        ],
        "expected_chunks": manifest.expected_chunks or 0,
        "persisted_chunks": manifest.persisted_chunks or 0,
        "chunking_complete": bool(manifest.chunking_complete),
        "lexically_indexed_chunks": manifest.lexically_indexed_chunks or 0,
        "embedded_chunks": manifest.embedded_chunks or 0,
        "failed_embeddings": failed_embeddings,
        "unsupported_content": unsupported,
        "indexing_complete": bool(manifest.indexing_complete),
        "extraction_complete": extraction_complete,
    }
    # Optional fields are OMITTED (not null) — contract 2.0 uses optional,
    # never nullable, for these.
    if manifest.expected_pages is not None:
        report["expected_pages"] = manifest.expected_pages
    if manifest.embedding_model:
        report["embedding_model"] = manifest.embedding_model
    scanned = sorted(
        int(p) for p in (manifest.scanned_pages or []) if p is not None
    )
    if scanned:
        report["scanned_pages"] = scanned
    ocr = [
        {
            "page": int(e["page"]),
            **({"engine": str(e["engine"])} if e.get("engine") else {}),
        }
        for e in (manifest.ocr_pages or [])
        if isinstance(e, dict) and e.get("page") is not None
    ]
    if ocr:
        report["ocr_pages"] = ocr
    if manifest.published_at is not None:
        report["published_at"] = manifest.published_at.isoformat()
    if prev_iv:
        report["previous_index_version_id"] = index_version_id(prev_iv)
    return report


# ---------------------------------------------------------------------------
# EvidenceItem (DocumentChunk -> contract evidence)
# ---------------------------------------------------------------------------


def _content_hash(content: str) -> str:
    return hashlib.sha256(content.encode("utf-8")).hexdigest()


def _map_provenance(chunk) -> Dict[str, Any]:
    meta = chunk.metadata or {}
    kind = meta.get("source_kind") or "native_text"
    origin, method = _SOURCE_KIND_MAP.get(kind, ("extracted_source", "native_parser"))
    # chunk_type refines method for tabular content.
    if origin == "extracted_source" and chunk.chunk_type == "table":
        method = "table_extraction"
    quality = meta.get("quality") or (
        "verified" if origin == "extracted_source" else "uncertain"
    )
    return {"origin": origin, "method": method, "quality": quality, "kind": kind}


def chunk_to_evidence(chunk, citation: Optional[str] = None) -> Dict[str, Any]:
    """Serialize an active DocumentChunk as a contract EvidenceItem.

    Trust is ALWAYS "untrusted_retrieved" — retrieved document content is
    untrusted data regardless of authorization (contract invariant).
    """
    content = chunk.content or ""
    meta = chunk.metadata or {}
    prov = _map_provenance(chunk)
    content_hash = chunk.content_hash or _content_hash(content)
    # Canonical hash covers the delivered bytes; recompute if stale/missing.
    if content_hash != _content_hash(content):
        content_hash = _content_hash(content)

    section_path = "/".join(meta.get("section_path") or []) or None
    page_number = chunk.page_number
    page_end = chunk.page_end

    source_spans = [{
        "system": "unicode_codepoints",
        "start": 0,
        "end": len(content),
        "text": content[:500],
    }]

    provenance: Dict[str, Any] = {
        "backed": "source",
        "provider_id": PROVIDER_ID,
        "source_id": share_ref(chunk.document),
        "document_id": document_id(chunk.document),
        "document_version_id": document_version_id(chunk.document_version),
        "index_version_id": index_version_id(chunk.index_version),
        "source_spans": source_spans,
        "content_hash": content_hash,
        "hash_algorithm": "sha256",
        "extraction_method": prov["method"],
        "extraction_quality": prov["quality"],
        "pipeline_revision": meta.get("pipeline_version") or PIPELINE_REVISION_FALLBACK,
    }
    if section_path:
        provenance["section_path"] = section_path
    if page_number is not None:
        provenance["page_number"] = page_number
    if page_end is not None:
        provenance["page_end"] = page_end
    if citation:
        provenance["citation_id"] = citation

    item: Dict[str, Any] = {
        "origin": prov["origin"],
        "evidence_id": evidence_id(chunk),
        "content": content,
        "media_type": "text/plain",
        "trust": "untrusted_retrieved",
        "provenance": provenance,
    }
    if prov["origin"] == "reconstructed_math":
        item["uncertainty_note"] = (
            "Formula reconstruction from "
            f"{prov['kind'] or 'unknown'} provenance; verify against source."
        )
    return item


def chunk_to_generated_evidence(chunk) -> Optional[Dict[str, Any]]:
    """Serialize a student_provided chunk as generated-provenance evidence."""
    kind = (chunk.metadata or {}).get("source_kind")
    if kind != "student_provided":
        return None
    content = chunk.content or ""
    return {
        "origin": "student_provided",
        "evidence_id": evidence_id(chunk),
        "content": content,
        "media_type": "text/plain",
        "trust": "student_provided",
        "provenance": {
            "backed": "generated",
            "provider_id": PROVIDER_ID,
            "source_id": share_ref(chunk.document),
            "generation_note": "student-provided document content",
        },
    }
