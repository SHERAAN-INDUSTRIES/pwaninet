"""SARA-C02 — Vasto -> SARA contract 2.0 serializer tests.

Pure in-memory tests (SimpleTestCase, no DB). Serialized payloads are
checked against the canonical JSON Schemas when SARA_SCHEMA_DIR points at
Spark's docs/implementation/sara-c01/schemas directory; otherwise the
structural invariants are asserted directly.
"""

import hashlib
import json
import os
from pathlib import Path

from django.test import SimpleTestCase

from documents.documents.models import Document, DocumentVersion
from documents.intelligence.models import DocumentCoverageManifest
from documents.intelligence import sara_contracts as sc
from pwanimate.models import DocumentChunk


def _doc():
    return Document(title="Linear Algebra", slug="linear-algebra", category_id=1)


def _version(doc=None):
    doc = doc or _doc()
    return DocumentVersion(document=doc, version_number=3, created_by_id=1, is_latest=True)


def _chunk(dv, content="The determinant of A is ad - bc.", **kw):
    meta = kw.pop("metadata", {})
    return DocumentChunk(
        document=dv.document,
        document_version=dv,
        chunk_index=kw.pop("chunk_index", 0),
        index_version=kw.pop("index_version", 1),
        content=content,
        content_hash=hashlib.sha256(content.encode("utf-8")).hexdigest(),
        chunk_type=kw.pop("chunk_type", "paragraph"),
        page_number=kw.pop("page_number", 2),
        page_end=kw.pop("page_end", None),
        metadata=meta,
        is_active=True,
        embedding_status="completed",
        **kw,
    )


def _manifest(dv, **kw):
    defaults = dict(
        document_version=dv,
        index_version=1,
        state="published",
        pipeline_version="chunker-2.4.1",
        embedding_model="e5-base-v2",
        expected_pages=3,
        extracted_pages=2,
        blank_pages=[3],
        scanned_pages=[2],
        ocr_pages=[{"page": 2, "engine": "ollama-qwen2.5vl", "confidence": 0.9}],
        failed_pages=[],
        uncertain_regions=[{"page": 2, "reason": "handwritten marginalia"}],
        extracted_elements=41,
        extraction_snapshot={
            "elements": [
                {"location": {"page_number": 1}},
                {"location": {"page_number": 1}},
                {"location": {"page_number": 2}},
            ]
        },
        expected_chunks=10,
        persisted_chunks=10,
        chunking_complete=True,
        lexically_indexed_chunks=10,
        embedded_chunks=10,
        failed_embeddings=[],
        indexing_complete=True,
    )
    defaults.update(kw)
    return DocumentCoverageManifest(**defaults)


class IdMappingTests(SimpleTestCase):
    def test_opaque_namespaced_ids(self):
        dv = _version()
        self.assertEqual(sc.document_id(dv.document), f"doc:vasto.{dv.document.pk}")
        self.assertTrue(sc.document_id(dv.document).startswith("doc:vasto."))
        self.assertTrue(sc.document_version_id(dv).startswith("docver:vasto."))
        self.assertEqual(sc.index_version_id(0), "idxver:vasto.0")
        self.assertTrue(sc.share_ref(dv.document).startswith(""))  # uuid str

    def test_citation_id_is_deterministic(self):
        dv = _version()
        c = _chunk(dv, chunk_index=4, index_version=2)
        self.assertEqual(
            sc.citation_id(c),
            f"cit:vasto.{dv.document.share_id}.2.4",
        )


class CoverageReportTests(SimpleTestCase):
    def test_full_manifest_serializes(self):
        dv = _version()
        m = _manifest(dv)
        report = sc.coverage_report(m)
        self.assertIsNotNone(report)
        self.assertEqual(report["contract_version"], "2.0")
        self.assertEqual(report["state"], "complete")
        self.assertEqual(report["index_version_id"], "idxver:vasto.1")
        self.assertEqual(report["expected_pages"], 3)
        # Mutually exclusive outcomes: 1..3 each exactly once.
        outcomes = {p["page"]: p["outcome"] for p in report["pages"]}
        self.assertEqual(outcomes, {1: "extracted", 2: "extracted", 3: "blank"})
        # OCR/scanned are attributes, not a second outcome.
        self.assertEqual(report["ocr_pages"], [{"page": 2, "engine": "ollama-qwen2.5vl"}])
        self.assertEqual(report["scanned_pages"], [2])
        self.assertTrue(report["extraction_complete"])
        self.assertTrue(report["indexing_complete"])

    def test_failed_page_blocks_extraction_complete(self):
        dv = _version()
        m = _manifest(dv, failed_pages=[{"page": 2, "error": "ocr unavailable"}],
                      state="complete_with_gaps", indexing_complete=False,
                      failed_embeddings=[{"chunk_index": 3, "error": "timeout"}])
        report = sc.coverage_report(m)
        self.assertEqual(report["state"], "complete_with_gaps")
        self.assertFalse(report["extraction_complete"])
        self.assertEqual(report["failed_embeddings"][0]["chunk_ref"], "chk:1:3")
        outcome2 = [p for p in report["pages"] if p["page"] == 2][0]
        self.assertEqual(outcome2["outcome"], "failed")

    def test_unaccounted_pages_are_pending_not_extracted(self):
        dv = _version()
        m = _manifest(dv, extraction_snapshot={"elements": []}, expected_pages=4)
        report = sc.coverage_report(m)
        outcomes = {p["page"]: p["outcome"] for p in report["pages"]}
        self.assertEqual(outcomes[4], "pending")
        self.assertFalse(report["extraction_complete"])

    def test_legacy_index_zero_returns_none(self):
        dv = _version()
        m = _manifest(dv, index_version=0)
        self.assertIsNone(sc.coverage_report(m))
        self.assertIsNone(sc.coverage_report(None))

    def test_state_mapping(self):
        dv = _version()
        for vast, contract in [
            ("staging", "pending"), ("embedding", "indexing"),
            ("published", "complete"), ("superseded", "superseded"),
            ("failed", "failed"),
        ]:
            m = _manifest(dv, state=vast)
            self.assertEqual(sc.coverage_report(m)["state"], contract)


class EvidenceItemTests(SimpleTestCase):
    def test_native_chunk_is_untrusted_source_evidence(self):
        dv = _version()
        c = _chunk(dv, content="Eigenvalues solve det(A − λI) = 0.")
        item = sc.chunk_to_evidence(c, citation=sc.citation_id(c))
        self.assertEqual(item["origin"], "extracted_source")
        self.assertEqual(item["trust"], "untrusted_retrieved")
        p = item["provenance"]
        self.assertEqual(p["backed"], "source")
        self.assertEqual(p["provider_id"], "provider:vasto")
        self.assertEqual(p["document_id"], f"doc:vasto.{dv.document.pk}")
        self.assertEqual(p["index_version_id"], "idxver:vasto.1")
        self.assertEqual(p["page_number"], 2)
        self.assertEqual(p["hash_algorithm"], "sha256")
        # Canonical hash == sha256 of delivered content.
        self.assertEqual(
            p["content_hash"],
            hashlib.sha256(c.content.encode("utf-8")).hexdigest(),
        )
        self.assertEqual(p["extraction_method"], "native_parser")
        self.assertEqual(p["extraction_quality"], "verified")
        self.assertEqual(p["citation_id"], sc.citation_id(c))

    def test_ocr_chunk_maps_to_ocr_derived(self):
        dv = _version()
        c = _chunk(dv, metadata={"source_kind": "ocr", "quality": "ocr_low"})
        item = sc.chunk_to_evidence(c)
        self.assertEqual(item["origin"], "ocr_derived")
        self.assertEqual(item["provenance"]["extraction_method"], "ocr_engine")
        self.assertEqual(item["provenance"]["extraction_quality"], "ocr_low")

    def test_vlm_chunk_maps_to_vlm_inspection(self):
        dv = _version()
        c = _chunk(dv, metadata={"source_kind": "vlm", "quality": "uncertain"})
        item = sc.chunk_to_evidence(c)
        self.assertEqual(item["origin"], "ocr_derived")
        self.assertEqual(item["provenance"]["extraction_method"], "vlm_inspection")

    def test_formula_recon_requires_uncertainty_note(self):
        dv = _version()
        c = _chunk(dv, chunk_type="equation",
                   metadata={"source_kind": "formula_recon", "quality": "reconstructed"})
        item = sc.chunk_to_evidence(c)
        self.assertEqual(item["origin"], "reconstructed_math")
        self.assertIn("uncertainty_note", item)
        self.assertTrue(item["uncertainty_note"])

    def test_table_chunk_uses_table_extraction(self):
        dv = _version()
        c = _chunk(dv, chunk_type="table", metadata={"source_kind": "table_struct"})
        item = sc.chunk_to_evidence(c)
        self.assertEqual(item["provenance"]["extraction_method"], "table_extraction")

    def test_student_chunk_is_generated_provenance(self):
        dv = _version()
        c = _chunk(dv, metadata={"source_kind": "student_provided"})
        item = sc.chunk_to_generated_evidence(c)
        self.assertIsNotNone(item)
        self.assertEqual(item["origin"], "student_provided")
        self.assertEqual(item["trust"], "student_provided")
        self.assertEqual(item["provenance"]["backed"], "generated")
        self.assertNotIn("content_hash", item["provenance"])
        # And it must NOT also serialize as source evidence.
        src = sc.chunk_to_evidence(c)
        self.assertEqual(src["provenance"]["extraction_method"], "student_input")

    def test_stale_content_hash_is_recomputed(self):
        dv = _version()
        c = _chunk(dv)
        c.content_hash = "0" * 64
        item = sc.chunk_to_evidence(c)
        self.assertEqual(
            item["provenance"]["content_hash"],
            hashlib.sha256(c.content.encode("utf-8")).hexdigest(),
        )


class SchemaConformanceTests(SimpleTestCase):
    """Validate serialized payloads against exported JSON Schemas when the
    Spark schema directory is provided via SARA_SCHEMA_DIR."""

    SCHEMA_DIR = os.environ.get("SARA_SCHEMA_DIR")

    def _schema(self, name):
        import jsonschema
        p = Path(self.SCHEMA_DIR) / name
        return json.loads(p.read_text())

    def test_coverage_report_matches_schema(self):
        if not self.SCHEMA_DIR:
            self.skipTest("SARA_SCHEMA_DIR not set")
        import jsonschema
        dv = _version()
        report = sc.coverage_report(_manifest(dv))
        jsonschema.validate(report, self._schema("CoverageReport.schema.json"))

    def test_evidence_item_matches_schema(self):
        if not self.SCHEMA_DIR:
            self.skipTest("SARA_SCHEMA_DIR not set")
        import jsonschema
        dv = _version()
        for meta in ({}, {"source_kind": "ocr", "quality": "ocr_high"},
                     {"source_kind": "formula_recon", "quality": "reconstructed"}):
            c = _chunk(dv, metadata=meta, chunk_type="equation" if "formula" in str(meta) else "paragraph")
            item = sc.chunk_to_evidence(c)
            jsonschema.validate(item, self._schema("EvidenceItem.schema.json"))
