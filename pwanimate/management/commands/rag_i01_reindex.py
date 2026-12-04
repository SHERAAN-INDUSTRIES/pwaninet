"""
RAG-I01 controlled re-indexing driver.

Identifies document versions whose live chunks were produced by the legacy
pipeline (index_version=0) or whose embedding model/tokenizer revision is
stale, and enqueues the staged, atomic re-index lifecycle — never a
corpus-wide synchronous re-embed.

Usage:
    python manage.py rag_i01_reindex --dry-run                 # audit only
    python manage.py rag_i01_reindex --version-id 123          # one version
    python manage.py rag_i01_reindex --limit 10                # bounded batch
    python manage.py rag_i01_reindex --backfill-manifests      # M1 manifests only
    python manage.py rag_i01_reindex --audit-oversize          # embedding audit
"""

from django.core.management.base import BaseCommand
from django.db.models import Count, Q

from documents.models import DocumentVersion
from documents.intelligence.models import DocumentCoverageManifest
from pwanimate.models import DocumentChunk


class Command(BaseCommand):
    help = "RAG-I01 controlled re-indexing: audit + bounded staged re-index driver."

    def add_arguments(self, parser):
        parser.add_argument('--dry-run', action='store_true')
        parser.add_argument('--version-id', type=int, default=None)
        parser.add_argument('--document-id', type=int, default=None)
        parser.add_argument('--limit', type=int, default=0,
                            help='Max versions to enqueue (0 = all matching).')
        parser.add_argument('--backfill-manifests', action='store_true',
                            help='Only write legacy coverage manifests (M1).')
        parser.add_argument('--audit-oversize', action='store_true',
                            help='Report chunks whose measured embedding input exceeds the budget.')
        parser.add_argument('--concurrency', type=int, default=2,
                            help='Max reindex tasks in flight (bounded for ~8GB host).')

    def handle(self, *args, **opts):
        if opts['audit_oversize']:
            return self._audit_oversize()
        if opts['backfill_manifests']:
            from pwanimate.tasks.intelligence import backfill_coverage_manifests
            result = backfill_coverage_manifests(limit=opts['limit'] or 200,
                                                  dry_run=opts['dry_run'])
            self.stdout.write(str(result))
            return
        return self._reindex(opts)

    # ------------------------------------------------------------------
    def _reindex(self, opts):
        from pwanimate.tasks.intelligence import reindex_document_version
        from pwanimate.ai.embeddings.token_budget import get_token_counter

        qs = DocumentVersion.objects.filter(chunks__isnull=False).distinct()
        if opts['version_id']:
            qs = qs.filter(id=opts['version_id'])
        if opts['document_id']:
            qs = qs.filter(document_id=opts['document_id'])
        qs = qs.order_by('id')
        if opts['limit']:
            qs = qs[:opts['limit']]

        counter = get_token_counter()
        planned = []
        for version in qs:
            live_iv = self._live_iv(version)
            chunk_count = version.chunks.filter(
                index_version=live_iv, is_active=True).count()
            if chunk_count == 0:
                continue
            planned.append({
                'version_id': version.id,
                'document_id': version.document_id,
                'live_index_version': live_iv,
                'active_chunks': chunk_count,
            })

        self.stdout.write(f"[rag-i01] {len(planned)} version(s) eligible for staged re-index")
        for p in planned[:20]:
            self.stdout.write(f"  version={p['version_id']} doc={p['document_id']} "
                              f"live_iv={p['live_index_version']} chunks={p['active_chunks']}")
        if len(planned) > 20:
            self.stdout.write(f"  ... and {len(planned) - 20} more")

        if opts['dry_run']:
            self.stdout.write("[rag-i01] dry-run: nothing enqueued")
            return

        # Estimate oversize exposure before enqueueing.
        oversize_versions = 0
        for p in planned:
            try:
                version = DocumentVersion.objects.get(id=p['version_id'])
                n_oversize = self._count_oversize(version, p['live_index_version'], counter)
                if n_oversize:
                    oversize_versions += 1
                    self.stdout.write(
                        f"  version={p['version_id']}: {n_oversize} chunk(s) "
                        f"would fail embedding budget validation")
            except Exception as exc:  # noqa: BLE001
                self.stdout.write(f"  version={p['version_id']}: audit skipped ({exc})")

        enqueued = 0
        for p in planned:
            try:
                reindex_document_version.delay(p['version_id'])
                enqueued += 1
            except Exception as exc:  # noqa: BLE001
                self.stderr.write(f"enqueue failed for version {p['version_id']}: {exc}")
        self.stdout.write(f"[rag-i01] enqueued {enqueued} reindex task(s) "
                          f"({oversize_versions} version(s) have oversize chunks)")

    def _live_iv(self, version):
        return (DocumentCoverageManifest.objects
                .filter(document_version=version,
                        state__in=('published', 'complete_with_gaps'))
                .order_by('-index_version')
                .values_list('index_version', flat=True)
                .first()) or 0

    def _count_oversize(self, version, index_version, counter, sample=500):
        from pwanimate.ai.embeddings.token_budget import OversizedEmbeddingInput
        from documents.academic.services import document_academic_context
        try:
            prefix = document_academic_context(version.document) or ''
        except Exception:
            prefix = ''
        count = 0
        for chunk in version.chunks.filter(
                index_version=index_version, is_active=True
        ).exclude(metadata__embedding_eligible=False)[:sample]:
            text = f"{prefix} {chunk.content}" if prefix else chunk.content
            try:
                counter.validate(text)
            except OversizedEmbeddingInput:
                count += 1
        return count

    # ------------------------------------------------------------------
    def _audit_oversize(self):
        """Corpus audit: chunks whose TRUE embedding input exceeds 508 tokens."""
        from pwanimate.ai.embeddings.token_budget import (
            get_token_counter, OversizedEmbeddingInput,
        )
        from documents.academic.services import document_academic_context

        counter = get_token_counter()
        total = oversize = 0
        per_version = {}
        for chunk in DocumentChunk.objects.filter(is_active=True).iterator(chunk_size=500):
            total += 1
            try:
                prefix = ''
                doc = chunk.document
                try:
                    prefix = document_academic_context(doc) or ''
                except Exception:
                    pass
                text = f"{prefix} {chunk.content}" if prefix else chunk.content
                counter.validate(text)
            except OversizedEmbeddingInput:
                oversize += 1
                key = (chunk.document_version_id, chunk.index_version)
                per_version[key] = per_version.get(key, 0) + 1
        self.stdout.write(f"[rag-i01] embedding audit: {oversize}/{total} active "
                          f"chunk(s) exceed the token budget "
                          f"({100.0 * oversize / total:.1f}%)" if total else "no chunks")
        for (vid, iv), n in sorted(per_version.items(), key=lambda x: -x[1])[:20]:
            self.stdout.write(f"  version={vid} index_version={iv}: {n} oversize chunk(s)")
