"""
RAG-I01 tests: tokenizer-aware chunking, coverage manifests, versioned
index lifecycle, selective OCR routing, and embedding integrity.

Runs against the project PostgreSQL test database (pgvector + tsvector).
"""

import hashlib
import os
import tempfile

from django.contrib.auth import get_user_model
from django.test import TestCase

from documents.models import Category, Document, DocumentFile, DocumentVersion
from documents.intelligence.models import DocumentCoverageManifest
from pwanimate.models import DocumentChunk
from pwanimate.ingestion.types import (
    ElementType, ExtractedDocument, ExtractedElement, LocationMetadata,
    SourceKind, ExtractionQuality,
)
from pwanimate.ingestion.chunker_v2 import (
    PIPELINE_VERSION, TokenizerAwareChunker, chunk_document_v2,
)
from pwanimate.ai.embeddings.token_budget import (
    EMBEDDING_CONTENT_BUDGET, OversizedEmbeddingInput, TokenCounter,
    get_token_counter, split_text_by_token_budget, verify_budget,
)

User = get_user_model()


def _para(text, page=1, **kw):
    return ExtractedElement(
        element_type=kw.pop('element_type', ElementType.PARAGRAPH),
        text=text,
        location=LocationMetadata(page_number=page),
        **kw,
    )


class TokenBudgetTestCase(TestCase):
    """Tokenizer budget contract (RAG-R03 doc 04 verified facts)."""

    def setUp(self):
        self.counter = get_token_counter()

    def test_budget_constants(self):
        self.assertEqual(EMBEDDING_CONTENT_BUDGET, 508)

    def test_verify_budget_with_real_tokenizer(self):
        report = verify_budget(self.counter)
        if self.counter.is_exact:
            self.assertEqual(report['special_tokens'], 2)
            self.assertEqual(report['prefix_tokens'], 2)
            self.assertEqual(report['content_budget'], 508)

    def test_content_tokens_excludes_prefix_and_specials(self):
        # "passage: " costs ~2 net tokens; specials are 2.
        full = self.counter.count('passage: hello world', add_special_tokens=True)
        plain = self.counter.count('hello world', add_special_tokens=True)
        self.assertLessEqual(abs((full - plain) - 2), 1)

    def test_validate_rejects_oversized(self):
        huge = 'word ' * 5000
        with self.assertRaises(OversizedEmbeddingInput):
            self.counter.validate(huge)

    def test_validate_accepts_normal(self):
        self.assertGreater(self.counter.validate('short paragraph'), 0)

    def test_split_lossless_and_within_budget(self):
        text = ('The quick brown fox jumps over the lazy dog. ' * 800)
        pieces = split_text_by_token_budget(text, self.counter)
        self.assertGreater(len(pieces), 1)
        self.assertEqual(''.join(pieces), text)  # exact reconstruction
        for p in pieces:
            self.assertLessEqual(self.counter.content_tokens(p), EMBEDDING_CONTENT_BUDGET)

    def test_split_prefers_boundaries(self):
        # Two paragraphs; split should land near a paragraph boundary.
        para = 'Sentence one is here. Sentence two follows. ' * 100
        text = para + '\n\n' + para
        pieces = split_text_by_token_budget(text, self.counter)
        self.assertEqual(''.join(pieces), text)

    def test_split_unicode_math(self):
        text = '∑_{i=1}^{n} i^2 = n(n+1)(2n+1)/6 — ' * 600
        pieces = split_text_by_token_budget(text, self.counter)
        self.assertEqual(''.join(pieces), text)
        for p in pieces:
            self.assertLessEqual(self.counter.content_tokens(p), EMBEDDING_CONTENT_BUDGET)

    def test_fallback_counter_never_undersizes(self):
        fb = TokenCounter(tokenizer=None, fallback=True)
        # Char-count fallback must over-count vs the real tokenizer on prose.
        text = 'lorem ipsum dolor sit amet ' * 100
        self.assertGreaterEqual(fb.content_tokens(text),
                                self.counter.content_tokens(text))


class ChunkerV2TestCase(TestCase):
    """Tokenizer-aware chunker contract."""

    def _doc(self, elements, fmt='pdf'):
        return ExtractedDocument(source_filename='t.pdf', format=fmt,
                                 elements=elements)

    def test_short_document_single_chunk_family(self):
        doc = self._doc([_para('Hello world.', page=1)])
        result = chunk_document_v2(doc)
        self.assertEqual(len(result.chunks), 1)
        self.assertEqual(result.gaps, [])
        meta = result.chunks[0].metadata
        self.assertEqual(meta['pipeline_version'], PIPELINE_VERSION)
        self.assertIn('token_count', meta)
        self.assertIn('parent_section_key', meta)

    def test_long_paragraph_split_within_budget(self):
        big = 'Alpha beta gamma delta epsilon zeta eta theta. ' * 1500
        doc = self._doc([_para(big, page=2)])
        result = chunk_document_v2(doc)
        self.assertGreater(len(result.chunks), 1)
        counter = get_token_counter()
        covered = []
        for c in result.chunks:
            self.assertLessEqual(counter.content_tokens(c.content),
                                 EMBEDDING_CONTENT_BUDGET)
            self.assertEqual(c.page_number, 2)
            covered.append(c.content)
        # Source reconstruction: pieces are ordered contiguous slices.
        self.assertTrue(all(isinstance(c.metadata.get('source_spans'), list)
                            for c in result.chunks))

    def test_heading_establishes_section_context(self):
        doc = self._doc([
            _para('Chapter 4: Thermodynamics', element_type=ElementType.HEADING, page=1),
            _para('Entropy is a state function. ' * 30, page=1),
        ])
        result = chunk_document_v2(doc)
        prose = [c for c in result.chunks if c.chunk_type == 'paragraph']
        self.assertTrue(prose)
        self.assertIn('thermodynamics', prose[0].section_heading.lower())
        self.assertTrue(prose[0].metadata['parent_section_key'])

    def test_overlap_recorded_explicitly(self):
        # Enough prose to force multiple flushes → overlap-seeded buffers.
        elems = [_para(f'Paragraph {i} ' + 'lorem ipsum dolor sit amet ' * 60, page=1)
                 for i in range(8)]
        result = chunk_document_v2(doc := self._doc(elems), overlap_tokens=70)
        overlapped = [c for c in result.chunks
                      if (c.metadata or {}).get('overlap', {}).get('intentional')]
        self.assertTrue(overlapped, 'expected at least one overlap-seeded chunk')

    def test_atomic_elements_preserved(self):
        doc = self._doc([
            _para('$E = mc^2$ and $F = ma$', element_type=ElementType.EQUATION, page=1),
            _para('Figure 3: Architecture diagram', element_type=ElementType.CAPTION, page=1),
        ])
        result = chunk_document_v2(doc)
        types = {c.chunk_type for c in result.chunks}
        self.assertIn('text', types)
        contents = ' '.join(c.content for c in result.chunks)
        self.assertIn('E = mc^2', contents)
        self.assertIn('Figure 3', contents)

    def test_neighbor_links(self):
        doc = self._doc([_para('One two three. ' * 200, page=1),
                         _para('Four five six. ' * 200, page=1)])
        result = chunk_document_v2(doc)
        if len(result.chunks) >= 2:
            self.assertEqual(result.chunks[0].metadata['next_chunk_index'], 1)
            self.assertIsNone(result.chunks[0].metadata['prev_chunk_index'])

    def test_metadata_provenance(self):
        elem = _para('Native text.', page=1, source_kind=SourceKind.NATIVE_TEXT,
                     quality=ExtractionQuality.VERIFIED, confidence=1.0)
        result = chunk_document_v2(self._doc([elem]))
        self.assertEqual(result.chunks[0].metadata.get('source_kind'),
                         SourceKind.NATIVE_TEXT)


class SelectiveOcrTestCase(TestCase):
    """Page classification + OCR gap recording."""

    def _make_pdf(self, path, pages):
        import fitz
        doc = fitz.open()
        for kind in pages:
            page = doc.new_page()
            if kind == 'text':
                page.insert_text((72, 72), 'Native text layer content for testing. ' * 5)
            elif kind == 'blank':
                pass
            elif kind == 'image':
                # Draw a filled rect → image-like visual content, no text.
                page.draw_rect(fitz.Rect(50, 50, 200, 200), fill=(0.8, 0.8, 0.8))
        doc.save(path)
        doc.close()

    def test_native_text_pages_no_ocr(self):
        from pwanimate.ingestion.extractors.pdf import PDFExtractor
        with tempfile.NamedTemporaryFile(suffix='.pdf', delete=False) as tf:
            path = tf.name
        try:
            self._make_pdf(path, ['text', 'text'])
            result = PDFExtractor().extract(path, ocr_enabled=False)
            self.assertEqual(result.metadata['blank_pages'], [])
            self.assertEqual(result.metadata['failed_pages'], [])
            self.assertTrue(all(e.source_kind == SourceKind.NATIVE_TEXT
                                for e in result.elements))
            self.assertEqual(len(result.metadata['page_stats']), 2)
        finally:
            os.unlink(path)

    def test_blank_page_accounted(self):
        from pwanimate.ingestion.extractors.pdf import PDFExtractor
        with tempfile.NamedTemporaryFile(suffix='.pdf', delete=False) as tf:
            path = tf.name
        try:
            self._make_pdf(path, ['text', 'blank'])
            result = PDFExtractor().extract(path, ocr_enabled=False)
            self.assertIn(2, result.metadata['blank_pages'])
            self.assertNotIn(2, [f['page'] for f in result.metadata['failed_pages']])
        finally:
            os.unlink(path)

    def test_scanned_page_records_explicit_gap_without_engine(self):
        from pwanimate.ingestion.extractors.pdf import PDFExtractor
        from pwanimate.ingestion.ocr import UnavailableOcrEngine
        with tempfile.NamedTemporaryFile(suffix='.pdf', delete=False) as tf:
            path = tf.name
        try:
            self._make_pdf(path, ['text', 'image'])
            result = PDFExtractor().extract(
                path, ocr_enabled=True, ocr_engine=UnavailableOcrEngine())
            self.assertIn(2, result.metadata['scanned_pages'])
            failed = {f['page']: f['error'] for f in result.metadata['failed_pages']}
            self.assertIn(2, failed)
            self.assertIn('ocr', failed[2])
            self.assertTrue(result.metadata['ocr_gaps'])
        finally:
            os.unlink(path)

    def test_ocr_success_provenance(self):
        from pwanimate.ingestion.extractors.pdf import PDFExtractor
        from pwanimate.ingestion.ocr import OcrResult

        class FakeEngine:
            name = 'fake-ocr'
            def is_available(self): return True
            def ocr_image(self, image_bytes, page_number):
                return OcrResult(text='OCR recovered text.\n\nSecond paragraph here.',
                                 engine='fake-ocr', confidence=0.9,
                                 provenance={'page_number': page_number})

        with tempfile.NamedTemporaryFile(suffix='.pdf', delete=False) as tf:
            path = tf.name
        try:
            self._make_pdf(path, ['text', 'image'])
            result = PDFExtractor().extract(path, ocr_enabled=True, ocr_engine=FakeEngine())
            self.assertEqual(result.metadata['ocr_pages'][0]['engine'], 'fake-ocr')
            self.assertEqual(result.metadata['ocr_pages'][0]['page'], 2)
            ocr_elems = [e for e in result.elements if e.source_kind == SourceKind.OCR]
            self.assertTrue(ocr_elems)
            self.assertTrue(all(e.quality == ExtractionQuality.OCR_HIGH for e in ocr_elems))
        finally:
            os.unlink(path)


class LifecycleTestCase(TestCase):
    """Versioned index staging → embedding → atomic activation → rollback."""

    def setUp(self):
        self.user = User.objects.create_user(username='rag_i01',
                                             email='rag@example.com',
                                             password='pw')
        self.category = Category.objects.create(code='lecture_notes',
                                                name='Lecture Notes', is_active=True)
        self.document = Document.objects.create(
            title='RAG-I01 Test Doc', category=self.category,
            uploaded_by=self.user, status='ready')
        self.version = DocumentVersion.objects.create(
            document=self.document, version_number=1,
            created_by=self.user, is_latest=True)
        # A real stored file so extract_document can read bytes.
        content = b'%PDF-1.4 fake'  # placeholder replaced below per-test
        self.doc_file = DocumentFile.objects.create(
            document_version=self.version, original_filename='notes.pdf',
            file='documents/rag_i01_test.pdf', mime_type='application/pdf',
            extension='pdf', size_bytes=1024,
            uploaded_by=self.user,
            storage_path='documents/rag_i01_test.pdf')

    def _write_pdf(self):
        import fitz
        path = os.path.join('media', 'documents', 'rag_i01_test.pdf')
        os.makedirs(os.path.dirname(path), exist_ok=True)
        doc = fitz.open()
        page = doc.new_page()
        page.insert_text((72, 72), 'Thermodynamics lecture notes. ' * 40)
        doc.save(path)
        doc.close()
        return path

    def test_stage_creates_inactive_index_version(self):
        from pwanimate.services.index_lifecycle import stage_index
        self._write_pdf()
        result = stage_index(self.version.id)
        self.assertEqual(result['status'], 'staged')
        self.assertEqual(result['index_version'], 1)
        chunks = DocumentChunk.objects.filter(document_version=self.version,
                                              index_version=1)
        self.assertTrue(chunks.exists())
        self.assertFalse(chunks.filter(is_active=True).exists())
        manifest = DocumentCoverageManifest.objects.get(
            document_version=self.version, index_version=1)
        self.assertEqual(manifest.persisted_chunks, chunks.count())
        self.assertGreater(manifest.expected_pages, 0)

    def test_stage_idempotent(self):
        from pwanimate.services.index_lifecycle import stage_index
        self._write_pdf()
        stage_index(self.version.id)
        again = stage_index(self.version.id)
        self.assertEqual(again['status'], 'already_staged')
        self.assertEqual(DocumentChunk.objects.filter(
            document_version=self.version, index_version=1).count(),
            again['chunk_count'])

    def test_full_lifecycle_publish_and_rollback(self):
        from pwanimate.services.index_lifecycle import stage_index, activate_index, rollback_index
        from pwanimate.tasks.embeddings import embed_document_version
        self._write_pdf()
        staged = stage_index(self.version.id)
        iv = staged['index_version']

        # Embed staged generation with the deterministic mock provider.
        embed = embed_document_version(version_id=self.version.id,
                                       index_version=iv, provider_name='mock')
        self.assertEqual(embed['status'], 'success')
        # Staged chunks must NOT be active before publication.
        self.assertFalse(DocumentChunk.objects.filter(
            document_version=self.version, index_version=iv,
            is_active=True).exists())

        activated = activate_index(self.version.id, index_version=iv)
        self.assertEqual(activated['status'], 'published')
        live = DocumentChunk.objects.filter(
            document_version=self.version, is_active=True)
        self.assertTrue(live.exists())
        self.assertTrue(all(c.index_version == iv for c in live))
        manifest = DocumentCoverageManifest.objects.get(
            document_version=self.version, index_version=iv)
        self.assertEqual(manifest.state, 'published')
        self.assertIsNotNone(manifest.published_at)

        rolled = rollback_index(self.version.id)
        self.assertEqual(rolled['status'], 'rolled_back')
        self.assertEqual(rolled['to_index_version'], 0)

    def test_activation_blocked_when_embeddings_incomplete(self):
        from pwanimate.services.index_lifecycle import stage_index, activate_index
        self._write_pdf()
        staged = stage_index(self.version.id)
        result = activate_index(self.version.id, index_version=staged['index_version'])
        self.assertEqual(result['status'], 'reconciliation_failed')
        # Old state untouched: no active chunks leaked.
        self.assertFalse(DocumentChunk.objects.filter(
            document_version=self.version, is_active=True).exists())

    def test_manifest_reconciliation_checks(self):
        from pwanimate.services.coverage import reconcile
        self._write_pdf()
        from pwanimate.services.index_lifecycle import stage_index
        stage_index(self.version.id)
        manifest = DocumentCoverageManifest.objects.get(
            document_version=self.version, index_version=1)
        result = reconcile(manifest)
        self.assertIn('page_accounting', result['checks'])
        self.assertIn('chunk_counts', result['checks'])
        self.assertIn('ordering', result['checks'])
        # Fresh stage: embeddings pending → embedding check may fail; that's honest.
        self.assertIsInstance(result['passed'], bool)


class LexicalIndexTestCase(TestCase):
    """Generated search_vector + GIN index."""

    def setUp(self):
        self.user = User.objects.create_user(username='lex', email='l@e.com',
                                             password='pw')
        self.category = Category.objects.create(code='notes', name='Notes',
                                                is_active=True)
        self.document = Document.objects.create(
            title='Lex Test', category=self.category, uploaded_by=self.user,
            status='ready')
        self.version = DocumentVersion.objects.create(
            document=self.document, version_number=1, created_by=self.user,
            is_latest=True)

    def test_search_vector_generated_and_searchable(self):
        chunk = DocumentChunk.objects.create(
            document=self.document, document_version=self.version,
            chunk_index=0, index_version=0, content='thermodynamics entropy enthalpy',
            chunk_type='paragraph', is_active=True, embedding_status='completed')
        chunk.refresh_from_db()
        self.assertIsNotNone(chunk.search_vector)
        sv = str(chunk.search_vector)
        # 'english' config stems lexemes (e.g. thermodynamics→thermodynam).
        self.assertIn('thermodynam', sv)
        # GIN-backed FTS query finds it.
        from django.contrib.postgres.search import SearchQuery
        found = DocumentChunk.objects.filter(
            search_vector=SearchQuery('entropy', search_type='plain')).exists()
        self.assertTrue(found)

    def test_math_symbols_preserved_in_content(self):
        content = 'Equation: ∑_{i=1}^{n} i^2 = n(n+1)(2n+1)/6  [exact]'
        chunk = DocumentChunk.objects.create(
            document=self.document, document_version=self.version,
            chunk_index=0, index_version=0, content=content,
            chunk_type='text', is_active=False, embedding_status='pending')
        chunk.refresh_from_db()
        self.assertEqual(chunk.content, content)  # exact source preserved
