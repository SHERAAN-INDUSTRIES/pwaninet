"""
RAG-I02-A corpus seeder — adapted from RAG-R04 experiments/seed_corpus.py.

Seeds the SAME synthetic RAG-R04 corpus into the isolated I02-A database
(``pwaninet_ragi02a``) through the real chunker + spark_vector embeddings, so
retrieval variants can be compared against the frozen RAG-R04 baseline.

Differences vs RAG-R04 seeder:
- sys.path / output paths point at this worktree and docs/implementation/rag-i02-a.
- Embedding failures on oversized chunks are recorded as gaps (embedding_status
  stays 'failed') instead of aborting — RAG-I01 made spark_vector reject
  oversized inputs explicitly.

Run from repo root:
  DB_HOST=127.0.0.1 DB_NAME=pwaninet_ragi02a DB_USER=postgres DB_PASSWORD=postgres \
  PWANIMATE_SELFHOSTED_EMBEDDINGS_URL=http://127.0.0.1:18100/v1/embeddings \
  venv/bin/python docs/implementation/rag-i02-a/experiments/seed_corpus.py
"""
import json
import os
import sys

REPO = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "..", "..", ".."))
sys.path.insert(0, REPO)
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import django
django.setup()

from django.contrib.auth import get_user_model

from documents.models import (
    AcademicUnit, AcademicYear, Category, Document, DocumentAcademicUnit,
    DocumentFile, DocumentVersion, Semester, StudentUnitEnrollment,
)
from documents.services.search_service import SearchService
from pwanimate.ingestion.chunker import StructureAwareChunker
from pwanimate.ingestion.types import (
    ExtractedDocument, ExtractedElement, LocationMetadata,
)
from pwanimate.models import DocumentChunk
from pwanimate.ai.embeddings.selfhosted import SelfHostedEmbeddingProvider

from corpus_content import DOCS

User = get_user_model()
OUT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "fixtures")
MANIFEST = os.path.join(OUT, "corpus_manifest.json")

KIND_TO_TYPE = {
    "chapter": "heading", "section": "heading",
    "definition": "paragraph", "theorem": "paragraph",
    "proof": "paragraph", "example": "paragraph",
    "exercise": "paragraph", "table": "table",
    "notes": "paragraph", "adversarial": "paragraph",
}


def get_or_create_user(username, **kw):
    u, _ = User.objects.get_or_create(username=username, defaults={
        "email": f"{username}@rag-i02a.invalid", "password": "!",
        **kw,
    })
    return u


def pick_category():
    cats = list(Category.objects.filter(is_active=True))
    for c in cats:
        if c.code in ("other", "textbook", "lecture_notes"):
            return c
    return cats[0] if cats else Category.objects.create(
        code="rag_r04", name="RAG Synthetic", description="synthetic",
        is_active=True)


def build_elements(spec):
    elements = []
    page = 1
    for s in spec["sections"]:
        elements.append(ExtractedElement(
            element_type="heading", text=s["heading"],
            location=LocationMetadata(
                page_number=page, section_heading=s["heading"]),
            metadata={"section_kind": s["kind"]},
        ))
        for pi, para in enumerate(s["paragraphs"]):
            el = ExtractedElement(
                element_type=KIND_TO_TYPE.get(s["kind"], "paragraph"),
                text=para,
                location=LocationMetadata(
                    page_number=page, section_heading=s["heading"]),
                metadata={"section_kind": s["kind"]},
            )
            elements.append(el)
            if pi % 2 == 1:
                page += 1
    return elements, page


def main():
    os.makedirs(OUT, exist_ok=True)
    owner = get_or_create_user("rag_i02a_owner")
    student_a = get_or_create_user("rag_i02a_student_a")
    student_b = get_or_create_user("rag_i02a_student_b")
    student_c = get_or_create_user("rag_i02a_student_c")
    category = pick_category()
    print("category:", category.code, category.name)

    unit_cache = {}

    def get_unit(code):
        if code not in unit_cache:
            try:
                unit_cache[code] = AcademicUnit.objects.get(code=code)
            except AcademicUnit.DoesNotExist:
                unit_cache[code] = None
        return unit_cache[code]

    sem = Semester.objects.filter(is_current=True).first() or Semester.objects.first()
    yr = AcademicYear.objects.filter(is_current=True).first() or AcademicYear.objects.first()
    for u, code in [(student_a, "SMA B203"), (student_a, "SCS B207"),
                    (student_b, "SCS B207")]:
        au = get_unit(code)
        if au:
            enr, _ = StudentUnitEnrollment.objects.get_or_create(
                user=u, academic_unit=au, is_active=True,
                defaults={"academic_level": None, "semester": sem,
                          "academic_year": yr})
            if enr.semester_id is None:
                enr.semester = sem
                enr.academic_year = yr
                enr.save()
            print("enrolled", u.username, "->", code)
        else:
            print("MISSING UNIT", code)

    provider = SelfHostedEmbeddingProvider(
        url=os.environ.get(
            "PWANIMATE_SELFHOSTED_EMBEDDINGS_URL",
            "http://127.0.0.1:18100/v1/embeddings"),
        timeout=30, batch_size=4)
    assert provider.is_configured()

    chunker = StructureAwareChunker()
    manifest = {"documents": [], "gaps": []}
    all_chunk_texts = []
    text_to_pending = []

    for spec in DOCS:
        rslug = f"rag-r04-{spec['slug']}"
        doc_obj, created = Document.objects.get_or_create(
            slug=rslug,
            defaults={
                "title": spec["title"], "description": spec["description"],
                "category": category,
                "visibility": spec["visibility"],
                "status": "ready", "is_available": True,
                "uploaded_by": owner,
            })
        if not created:
            doc_obj.title = spec["title"]
            doc_obj.description = spec["description"]
            doc_obj.visibility = spec["visibility"]
            doc_obj.status = "ready"
            doc_obj.save()
            DocumentChunk.objects.filter(document=doc_obj).delete()

        version, _ = DocumentVersion.objects.get_or_create(
            document=doc_obj, version_number=1,
            defaults={"change_notes": "rag-i02a synthetic seed",
                      "created_by": owner, "is_latest": True})
        if not version.is_latest:
            version.is_latest = True
            version.save()

        DocumentFile.objects.get_or_create(
            document_version=version,
            defaults={
                "file": f"rag_r04/{rslug}.pdf",
                "original_filename": f"{spec['slug']}.pdf",
                "storage_path": f"rag_r04/{rslug}.pdf",
                "mime_type": "application/pdf", "extension": "pdf",
                "size_bytes": 1024, "thumbnail_path": "",
                "preview_path": "", "processing_status": "completed",
                "processing_error": "", "uploaded_by": owner,
            })

        if spec.get("unit"):
            au = get_unit(spec["unit"])
            if au:
                dau, _ = DocumentAcademicUnit.objects.get_or_create(
                    document=doc_obj, academic_unit=au,
                    defaults={"is_primary": True})
                if dau.semester_id is None:
                    dau.semester = sem
                    dau.academic_year = yr
                    dau.save()

        elements, total_pages = build_elements(spec)
        extracted = ExtractedDocument(
            source_filename=f"{spec['slug']}.pdf", format="pdf",
            elements=elements,
            metadata={"total_pages": total_pages,
                      "source_format": "pdf"})
        chunks = chunker.chunk(extracted)
        print(f"{spec['slug']}: {len(chunks)} chunks "
              f"({len(elements)} elements, {total_pages} pages)")

        doc_chunks = []
        for i, c in enumerate(chunks):
            dc = DocumentChunk(
                document=doc_obj, document_version=version,
                chunk_index=i, content=c.content, chunk_type=c.chunk_type,
                page_number=c.page_number, page_end=c.page_end,
                section_heading=(c.section_heading or "")[:300],
                metadata=c.metadata or {}, is_active=True,
                embedding_status="pending",
                embedding_model=provider.get_model_name(),
            )
            doc_chunks.append(dc)
            all_chunk_texts.append(c.content)
            text_to_pending.append((spec, doc_obj, version, dc))

        manifest["documents"].append({
            "slug": spec["slug"], "rag_slug": rslug, "doc_id": doc_obj.id,
            "title": spec["title"], "subject": spec["subject"],
            "unit": spec["unit"], "visibility": spec["visibility"],
            "n_chunks": len(chunks), "pages": total_pages,
            "sections": [s["heading"] for s in spec["sections"]],
        })
        spec["_doc_obj"] = doc_obj
        spec["_version"] = version
        spec["_chunks"] = doc_chunks

    # Embed in batches; oversized/failed chunks recorded as explicit gaps.
    print(f"embedding {len(all_chunk_texts)} chunks via spark_vector...")
    vectors = [None] * len(all_chunk_texts)
    batch_size = 16
    for start in range(0, len(all_chunk_texts), batch_size):
        batch = all_chunk_texts[start:start + batch_size]
        try:
            vs = provider.embed_texts(batch, task_type="RETRIEVAL_DOCUMENT")
            for j, v in enumerate(vs):
                vectors[start + j] = v
        except Exception as exc:  # noqa: BLE001 — record gap, keep seeding
            print(f"embed batch {start} failed: {exc}")
            manifest["gaps"].append({"batch_start": start, "error": str(exc)[:300]})

    for (spec, doc_obj, version, dc), vec in zip(text_to_pending, vectors):
        if vec is not None:
            dc.embedding = vec
            dc.embedding_status = "completed"
        else:
            dc.embedding_status = "failed"
            dc.metadata = {**(dc.metadata or {}),
                           "embedding_gap": "embed_batch_failed"}
        dc.save()

    for spec in DOCS:
        SearchService().index_document(spec["_doc_obj"], ocr_text=None)

    for m in manifest["documents"]:
        doc_obj = Document.objects.get(slug=m["rag_slug"])
        m["doc_id"] = doc_obj.id
        version = doc_obj.versions.filter(is_latest=True).first()
        m["version_id"] = version.id if version else None
        chunks = DocumentChunk.objects.filter(document=doc_obj).order_by("chunk_index")
        m["chunk_ids"] = list(chunks.values_list("id", flat=True))
        m["chunk_hashes"] = list(chunks.values_list("content_hash", flat=True))
        m["chunk_pages"] = list(chunks.values_list("page_number", flat=True))
        m["chunk_sections"] = list(chunks.values_list("section_heading", flat=True))
        m["n_embedded"] = chunks.filter(embedding_status="completed").count()

    with open(MANIFEST, "w") as f:
        json.dump(manifest, f, indent=2)
    print("manifest ->", MANIFEST)
    print("total docs:", len(manifest["documents"]),
          "total chunks:", sum(len(m["chunk_ids"]) for m in manifest["documents"]))


if __name__ == "__main__":
    main()
