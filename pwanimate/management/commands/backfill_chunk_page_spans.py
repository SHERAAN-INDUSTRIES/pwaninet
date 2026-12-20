"""Backfill per-page character spans for multi-page document chunks.

Uses the source PDF to locate each page boundary inside the stored chunk
content, then stores ``metadata.page_spans = [{page, start, end}, ...]``.
Evidence serialization uses these spans to cite the exact PDF page.
"""
from __future__ import annotations

from django.core.management.base import BaseCommand

from pwanimate.models import DocumentChunk


def _norm_map(text: str):
    out = []
    mapping = []
    in_ws = False
    for index, char in enumerate(text):
        if char.isspace():
            if not in_ws and out:
                out.append(" ")
                mapping.append(index)
            in_ws = True
        else:
            out.append(char)
            mapping.append(index)
            in_ws = False
    return "".join(out), mapping


class Command(BaseCommand):
    help = "Backfill metadata.page_spans on multi-page document chunks from a PDF."

    def add_arguments(self, parser):
        parser.add_argument("--document", type=int, required=True)
        parser.add_argument("--doc-version", dest="version", type=int, default=0)
        parser.add_argument("--pdf", required=True)

    def handle(self, *args, **opts):
        import pymupdf

        doc_id = opts["document"]
        version_id = opts["version"]
        qs = DocumentChunk.objects.filter(document_id=doc_id, is_active=True)
        if version_id:
            qs = qs.filter(document_version_id=version_id)
        updated = 0
        skipped = 0
        with pymupdf.open(opts["pdf"]) as pdf:
            for chunk in qs:
                first = chunk.page_number
                last = chunk.page_end or first
                if not first or not last or last <= first:
                    continue
                normalized, mapping = _norm_map(chunk.content or "")
                boundaries = []
                cursor = 0
                ok = True
                for page in range(first + 1, last + 1):
                    if page > pdf.page_count:
                        ok = False
                        break
                    page_norm, _ = _norm_map(pdf[page - 1].get_text())
                    probe = page_norm.strip()[:50]
                    pos = normalized.find(probe, cursor) if probe else -1
                    if pos < 0:
                        ok = False
                        break
                    boundaries.append((page, mapping[pos]))
                    cursor = pos + 1
                if not ok:
                    skipped += 1
                    continue
                spans = []
                start = 0
                for page, offset in boundaries:
                    spans.append({"page": first if not spans else spans[-1]["page"],
                                  "start": start, "end": offset})
                    start = offset
                spans.append({"page": last, "start": start, "end": len(chunk.content or "")})
                # Fix page labels for each span in order.
                pages = [first] + [p for p, _ in boundaries]
                for span, page in zip(spans, pages):
                    span["page"] = page
                meta = dict(chunk.metadata or {})
                meta["page_spans"] = spans
                meta["page_locator"] = "pdf_page_1_based"
                chunk.metadata = meta
                chunk.save(update_fields=["metadata"])
                updated += 1
        self.stdout.write(f"updated={updated} skipped={skipped}")
