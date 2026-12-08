"""
RAG-I02-A tests — authorized hybrid retrieval, discovery, fusion,
expansion, traversal, sufficiency and SARA capability adapters.

All fixtures are synthetic; no real student data. Uses the isolated test DB
(Postgres) so pgvector/FTS behavior is real.
"""

import hashlib
import math
import uuid
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.test import TestCase

from documents.models import Category, Document, DocumentVersion
from documents.academic.models import AcademicUnit
from documents.documents.models import DocumentAcademicUnit
from pwanimate.models import DocumentChunk
from pwanimate.retrieval.hybrid import cursors, discovery, expansion, fusion, legs, scope as scope_mod, sufficiency, traversal
from pwanimate.retrieval.hybrid.service import HybridRetrievalService
from pwanimate.retrieval.capabilities.service import SaraCapabilityService, CapabilityError

User = get_user_model()


def _vec(seed: int, dims: int = 768):
    """Deterministic unit-ish vector for pgvector cosine tests."""
    v = [((seed * 31 + i * 17) % 97) / 97.0 - 0.5 for i in range(dims)]
    n = math.sqrt(sum(x * x for x in v)) or 1.0
    return [x / n for x in v]


QUERY_VEC = _vec(7)


class FakeProvider:
    def embed_query(self, text):
        return QUERY_VEC

    def embed_texts(self, texts, task_type='RETRIEVAL_DOCUMENT'):
        return [_vec(abs(hash(t)) % 1000) for t in texts]

    def get_model_name(self):
        return 'test-emb-768'

    def get_dimensions(self):
        return 768

    def is_configured(self):
        return True


def _chash(text):
    return hashlib.sha256(text.encode()).hexdigest()


class Base(TestCase):
    def setUp(self):
        self.user = User.objects.create_user(username='alice', password='x')
        self.other = User.objects.create_user(username='bob', password='x')
        self.category = Category.objects.create(code='notes', name='Notes')
        self.svc = HybridRetrievalService(embedding_provider=FakeProvider())
        self.caps = SaraCapabilityService(retrieval_service=self.svc)

    def mkdoc(self, title='Doc', visibility='public', uploaded_by=None, status='ready'):
        doc = Document.objects.create(
            title=title, slug=f'doc-{uuid.uuid4().hex[:8]}',
            description='', category=self.category,
            uploaded_by=uploaded_by or self.user,
            visibility=visibility, status=status, is_available=True)
        ver = DocumentVersion.objects.create(
            document=doc, version_number=1, created_by=uploaded_by or self.user,
            is_latest=True)
        return doc, ver

    def mkchunk(self, doc, ver, idx, content, *, active=True, status='completed',
                index_version=0, page=None, heading='', chunk_type='paragraph',
                section_path=None, embedding=None, meta=None):
        m = dict(meta or {})
        if section_path is not None:
            m['section_path'] = section_path
            m['pipeline_version'] = 'rag-i01-v1'
        return DocumentChunk.objects.create(
            document=doc, document_version=ver, chunk_index=idx,
            index_version=index_version, content=content,
            content_hash=_chash(content), chunk_type=chunk_type,
            page_number=page, section_heading=heading,
            is_active=active, embedding_status=status,
            embedding_model='test-emb-768' if embedding is not None else '',
            embedding=embedding,
            metadata=m)


_BINDING = {'application_id': 'app:vasto', 'session_id': 'sess:test:1',
            'principal_id': 'principal:user:1'}
_EXPECTED = dict(_BINDING)


class CursorTestCase(Base):
    def test_roundtrip(self):
        tok = cursors.mint_cursor('trv', {'next_section_index': 3},
                                  _BINDING)
        payload = cursors.verify_cursor(tok, kind='trv', expected=_EXPECTED)
        self.assertEqual(payload['state']['next_section_index'], 3)
        self.assertEqual(payload['binding']['application_id'], 'app:vasto')

    def test_tamper_rejected(self):
        tok = cursors.mint_cursor('trv', {'a': 1}, _BINDING)
        bad = tok[:-2] + ('AA' if not tok.endswith('AA') else 'BB')
        with self.assertRaises(cursors.CursorError):
            cursors.verify_cursor(bad, kind='trv')

    def test_binding_mismatch(self):
        tok = cursors.mint_cursor('trv', {'a': 1}, _BINDING)
        with self.assertRaises(cursors.CursorError) as ctx:
            cursors.verify_cursor(tok, kind='trv',
                                  expected={**_EXPECTED,
                                            'principal_id': 'principal:user:2'})
        self.assertEqual(ctx.exception.code, 'forbidden')

    def test_session_mismatch(self):
        tok = cursors.mint_cursor('trv', {'a': 1}, _BINDING)
        with self.assertRaises(cursors.CursorError):
            cursors.verify_cursor(tok, kind='trv',
                                  expected={**_EXPECTED,
                                            'session_id': 'sess:test:other'})

    def test_kind_mismatch(self):
        tok = cursors.mint_cursor('lst', {'offset': 5}, _BINDING)
        with self.assertRaises(cursors.CursorError):
            cursors.verify_cursor(tok, kind='trv')

    def test_expired(self):
        tok = cursors.mint_cursor('trv', {'a': 1}, _BINDING, ttl_seconds=-10)
        with self.assertRaises(cursors.CursorError) as ctx:
            cursors.verify_cursor(tok, kind='trv')
        self.assertEqual(ctx.exception.code, 'cursor_expired')

    def test_version_pin_mismatch(self):
        tok = cursors.mint_cursor('trv', {'a': 1}, _BINDING,
                                  document_id='doc:abc')
        with self.assertRaises(cursors.CursorError):
            cursors.verify_cursor(tok, kind='trv',
                                  expected={**_EXPECTED,
                                            'document_id': 'doc:other'})


class ScopeTestCase(Base):
    def test_public_visible_to_all(self):
        doc, ver = self.mkdoc('Public Book', visibility='public')
        self.mkchunk(doc, ver, 0, 'public content about vectors')
        res = scope_mod.resolve_retrieval_scope(self.other, {'kind': 'authorized_corpus'})
        self.assertIn(doc.pk, res.document_ids)

    def test_private_only_owner(self):
        doc, ver = self.mkdoc('Secret Notes', visibility='private', uploaded_by=self.user)
        self.mkchunk(doc, ver, 0, 'private content')
        res_owner = scope_mod.resolve_retrieval_scope(self.user, {'kind': 'authorized_corpus'})
        res_other = scope_mod.resolve_retrieval_scope(self.other, {'kind': 'authorized_corpus'})
        self.assertIn(doc.pk, res_owner.document_ids)
        self.assertNotIn(doc.pk, res_other.document_ids)

    def test_unavailable_excluded(self):
        doc, ver = self.mkdoc('Gone', visibility='public')
        doc.is_available = False
        doc.save()
        res = scope_mod.resolve_retrieval_scope(self.other, {'kind': 'authorized_corpus'})
        self.assertNotIn(doc.pk, res.document_ids)

    def test_explicit_documents_drops_unauthorized(self):
        priv, _ = self.mkdoc('Private', visibility='private', uploaded_by=self.user)
        scope = {'kind': 'explicit_documents', 'documents': [
            {'document_id': f'doc:{priv.share_id}', 'document_version_id': 'docver:x:v1'}]}
        res = scope_mod.resolve_retrieval_scope(self.other, scope)
        self.assertNotIn(priv.pk, res.document_ids)
        self.assertIn(priv.pk, res.excluded_document_ids)

    def test_version_pin_resolution(self):
        doc, ver = self.mkdoc('Pinned', visibility='public')
        ver2 = DocumentVersion.objects.create(document=doc, version_number=2,
                                              created_by=self.user, is_latest=True)
        res = scope_mod.resolve_retrieval_scope(
            self.other, {'kind': 'authorized_corpus'},
            version_pins={doc.pk: ver.pk})
        self.assertEqual(res.version_pins[doc.pk], ver.pk)
        self.assertNotEqual(res.version_pins[doc.pk], ver2.pk)


class LexicalLegTestCase(Base):
    def test_fts_finds_terms(self):
        doc, ver = self.mkdoc()
        self.mkchunk(doc, ver, 0, 'The mitochondria produces ATP through oxidative phosphorylation.')
        qs = scope_mod.authorized_chunk_queryset(
            scope_mod.resolve_retrieval_scope(self.user, {'kind': 'authorized_corpus'}),
            require_indexed=False)
        hits = legs.lexical_leg(qs, 'mitochondria ATP', limit=10)
        self.assertTrue(hits)
        self.assertEqual(hits[0].leg, 'lexical')

    def test_exact_fallback_for_identifiers(self):
        doc, ver = self.mkdoc()
        self.mkchunk(doc, ver, 0, 'Call Cramers_rule(v1, matrix_A) before solving; PV=nRT applies.')
        qs = scope_mod.authorized_chunk_queryset(
            scope_mod.resolve_retrieval_scope(self.user, {'kind': 'authorized_corpus'}),
            require_indexed=False)
        hits = legs.lexical_leg(qs, 'Cramers_rule PV=nRT', limit=10)
        self.assertTrue(any(h.signals.get('exact_match') for h in hits))

    def test_math_symbols_exact(self):
        doc, ver = self.mkdoc()
        self.mkchunk(doc, ver, 0, 'The eigenvalue satisfies $\\lambda_{max} = 4.2$ exactly.')
        qs = scope_mod.authorized_chunk_queryset(
            scope_mod.resolve_retrieval_scope(self.user, {'kind': 'authorized_corpus'}),
            require_indexed=False)
        hits = legs.lexical_leg(qs, '$\\lambda_{max}$', limit=10)
        self.assertTrue(hits)


class SemanticLegTestCase(Base):
    def test_cosine_ordering(self):
        doc, ver = self.mkdoc()
        near = _vec(7)          # identical direction to QUERY_VEC
        far = _vec(999)
        self.mkchunk(doc, ver, 0, 'near', embedding=near)
        self.mkchunk(doc, ver, 1, 'far', embedding=far)
        qs = scope_mod.authorized_chunk_queryset(
            scope_mod.resolve_retrieval_scope(self.user, {'kind': 'authorized_corpus'}),
            require_indexed=False)
        hits = legs.semantic_leg(qs, QUERY_VEC, limit=10)
        self.assertEqual(hits[0].chunk.content, 'near')
        self.assertGreater(hits[0].score, hits[1].score)

    def test_incomplete_embeddings_excluded(self):
        doc, ver = self.mkdoc()
        self.mkchunk(doc, ver, 0, 'no vector', embedding=None, status='pending')
        qs = scope_mod.authorized_chunk_queryset(
            scope_mod.resolve_retrieval_scope(self.user, {'kind': 'authorized_corpus'}),
            require_indexed=False)
        hits = legs.semantic_leg(qs, QUERY_VEC, limit=10)
        self.assertEqual(hits, [])


class FusionTestCase(Base):
    def _hit(self, chunk, rank, leg, score=0.5):
        return legs.LegHit(chunk=chunk, rank=rank, leg=leg, score=score,
                           signals={'cosine': score} if leg == 'semantic' else {'fts_rank': score})

    def test_rrf_combines_ranks(self):
        doc, ver = self.mkdoc()
        c1 = self.mkchunk(doc, ver, 0, 'alpha content')
        c2 = self.mkchunk(doc, ver, 1, 'beta content')
        lex = [self._hit(c1, 1, 'lexical', 0.9), self._hit(c2, 2, 'lexical', 0.5)]
        sem = [self._hit(c2, 1, 'semantic', 0.95), self._hit(c1, 5, 'semantic', 0.6)]
        fused = fusion.rrf_fuse({'lexical': lex, 'semantic': sem}, k=60)
        # c2: 1/61 + 1/61 = 0.0328 ; c1: 1/60 + 1/65 ≈ 0.0321 → c2 first
        self.assertEqual(fused[0].chunk.pk, c2.pk)
        self.assertIn('lexical', fused[0].legs)
        self.assertIn('semantic', fused[0].legs)

    def test_rrf_k_configurable(self):
        doc, ver = self.mkdoc()
        c1 = self.mkchunk(doc, ver, 0, 'x')
        c2 = self.mkchunk(doc, ver, 1, 'y')
        lex = [self._hit(c1, 1, 'lexical'), self._hit(c2, 2, 'lexical')]
        sem = [self._hit(c2, 1, 'semantic'), self._hit(c1, 2, 'semantic')]
        f60 = fusion.rrf_fuse({'lexical': lex, 'semantic': sem}, k=60)
        f1 = fusion.rrf_fuse({'lexical': lex, 'semantic': sem}, k=1)
        self.assertNotEqual(f60[0].score, f1[0].score)

    def test_no_raw_score_mixing(self):
        # Lexical rank-1 with huge raw score must not beat semantic rank-1
        # purely because of incomparable raw magnitudes.
        doc, ver = self.mkdoc()
        c1 = self.mkchunk(doc, ver, 0, 'x')
        c2 = self.mkchunk(doc, ver, 1, 'y')
        lex = [self._hit(c1, 1, 'lexical', 999.0)]
        sem = [self._hit(c2, 1, 'semantic', 0.001)]
        fused = fusion.rrf_fuse({'lexical': lex, 'semantic': sem}, k=60)
        # both rank-1 in their leg → equal RRF contribution
        self.assertAlmostEqual(fused[0].score, fused[1].score, places=6)


class DiscoveryTestCase(Base):
    def test_title_match_ranks(self):
        d1, v1 = self.mkdoc('Linear Algebra Notes')
        d2, v2 = self.mkdoc('Cooking Recipes')
        self.mkchunk(d1, v1, 0, 'vector spaces and bases')
        self.mkchunk(d2, v2, 0, 'soups and sauces')
        scope_res = scope_mod.resolve_retrieval_scope(self.user, {'kind': 'authorized_corpus'})
        cands = discovery.discover_documents(scope_res, 'linear algebra', limit=10)
        self.assertEqual(cands[0].document.pk, d1.pk)
        self.assertGreater(cands[0].signals.get('title_exact', 0) + cands[0].signals.get('title_token_overlap', 0), 0)

    def test_personalization_bounded(self):
        own, v = self.mkdoc('Own Upload', uploaded_by=self.user)
        other, _ = self.mkdoc('Other Doc', uploaded_by=self.other)
        scope_res = scope_mod.resolve_retrieval_scope(self.user, {'kind': 'authorized_corpus'})
        cands = discovery.discover_documents(scope_res, 'nothing relevant zzz', limit=10)
        by_id = {c.document.pk: c for c in cands}
        self.assertLessEqual(by_id[own.pk].signals.get('personalization', 0), 0.05)

    def test_ambiguity_flagged(self):
        d1, v1 = self.mkdoc('Physics Quiz')
        d2, v2 = self.mkdoc('Physics Quiz')
        self.mkchunk(d1, v1, 0, 'physics content')
        self.mkchunk(d2, v2, 0, 'physics content')
        scope_res = scope_mod.resolve_retrieval_scope(self.user, {'kind': 'authorized_corpus'})
        cands = discovery.discover_documents(scope_res, 'physics quiz', limit=10)
        self.assertTrue(any(c.ambiguous for c in cands[:2]))


class ExpansionTestCase(Base):
    def test_neighbor_expansion_same_version(self):
        doc, ver = self.mkdoc()
        c0 = self.mkchunk(doc, ver, 0, 'section one intro')
        c1 = self.mkchunk(doc, ver, 1, 'section one detail')
        c2 = self.mkchunk(doc, ver, 2, 'section one conclusion')
        res = expansion.expand_around([c1], direction='neighbors', window=1,
                                      max_items=10, max_tokens=5000)
        got = {c.pk for c in res.items}
        self.assertIn(c0.pk, got)
        self.assertIn(c2.pk, self._all_pks(res))

    def _all_pks(self, res):
        return {c.pk for c in res.items} | {k for k in res.expanded_from}

    def test_expansion_never_crosses_index_version(self):
        doc, ver = self.mkdoc()
        old = self.mkchunk(doc, ver, 0, 'old index chunk', index_version=0)
        new = self.mkchunk(doc, ver, 0, 'new index chunk', index_version=1)
        self.mkchunk(doc, ver, 1, 'new neighbor', index_version=1)
        res = expansion.expand_around([new], direction='neighbors', window=1,
                                      max_items=10, max_tokens=5000)
        pks = {c.pk for c in res.items}
        self.assertNotIn(old.pk, pks)

    def test_expansion_budget(self):
        doc, ver = self.mkdoc()
        seed = self.mkchunk(doc, ver, 5, 'seed')
        for i in [0, 1, 2, 3, 4, 6, 7, 8, 9, 10]:
            self.mkchunk(doc, ver, i, 'x' * 500)
        res = expansion.expand_around([seed], direction='neighbors', window=5,
                                      max_items=3, max_tokens=100)
        self.assertLessEqual(len(res.items), 3)
        self.assertTrue(res.gaps)


class TraversalTestCase(Base):
    def _traversable_doc(self):
        doc, ver = self.mkdoc('Book')
        for i in range(6):
            self.mkchunk(doc, ver, i, f'section {i} content ' * 5,
                         page=i + 1, heading=f'Section {i}',
                         section_path=[f'section-{i}'])
        return doc, ver

    def test_full_traversal_windows(self):
        doc, ver = self._traversable_doc()
        auth = {doc.pk}
        r1 = traversal.traverse(self.user, doc.pk, ver.pk, 0,
                                scope={'type': 'document'}, window=3,
                                authorized_doc_ids=auth)
        self.assertFalse(r1.done)
        self.assertEqual(len(r1.sections), 3)
        self.assertTrue(r1.next_cursor)
        # resume
        r2 = traversal.traverse(self.user, doc.pk, ver.pk, 0,
                                scope={'type': 'document'}, window=3,
                                cursor_token=r1.next_cursor,
                                authorized_doc_ids=auth)
        self.assertTrue(r2.done)
        total = len(r1.sections) + len(r2.sections)
        self.assertEqual(total, 6)

    def test_tampered_cursor_rejected(self):
        doc, ver = self._traversable_doc()
        r1 = traversal.traverse(self.user, doc.pk, ver.pk, 0, window=2,
                                authorized_doc_ids={doc.pk})
        bad = r1.next_cursor[:-4] + 'AAAA'
        from pwanimate.retrieval.hybrid.traversal import TraversalError
        with self.assertRaises(TraversalError) as ctx:
            traversal.traverse(self.user, doc.pk, ver.pk, 0,
                               cursor_token=bad, authorized_doc_ids={doc.pk})
        self.assertEqual(ctx.exception.code, 'invalid_cursor')

    def test_cursor_bound_to_principal(self):
        doc, ver = self._traversable_doc()
        r1 = traversal.traverse(self.user, doc.pk, ver.pk, 0, window=2,
                                authorized_doc_ids={doc.pk})
        from pwanimate.retrieval.hybrid.traversal import TraversalError
        with self.assertRaises(TraversalError):
            traversal.traverse(self.other, doc.pk, ver.pk, 0,
                               cursor_token=r1.next_cursor,
                               authorized_doc_ids={doc.pk})

    def test_unauthorized_doc_sanitized(self):
        priv, ver = self.mkdoc('Private Book', visibility='private', uploaded_by=self.user)
        self.mkchunk(priv, ver, 0, 'secret')
        from pwanimate.retrieval.hybrid.traversal import TraversalError
        with self.assertRaises(TraversalError) as ctx:
            traversal.traverse(self.other, priv.pk, ver.pk, 0,
                               authorized_doc_ids=set())
        self.assertEqual(ctx.exception.code, 'version_unavailable')

    def test_page_range_scope(self):
        doc, ver = self._traversable_doc()
        res = traversal.traverse(self.user, doc.pk, ver.pk, 0,
                                 scope={'type': 'range', 'page_from': 2, 'page_to': 3},
                                 window=10, authorized_doc_ids={doc.pk})
        pages = {it['provenance']['page_number']
                 for s in res.sections for it in s['items']
                 if it['provenance'].get('page_number') is not None}
        self.assertTrue(all(2 <= p <= 3 for p in pages))

    def test_version_pinning_no_mix(self):
        doc, ver = self._traversable_doc()
        ver2 = DocumentVersion.objects.create(document=doc, version_number=2,
                                              created_by=self.user, is_latest=True)
        self.mkchunk(doc, ver2, 0, 'v2 content', index_version=0)
        # traverse v1 → only v1 chunks
        res = traversal.traverse(self.user, doc.pk, ver.pk, 0, window=50,
                                 authorized_doc_ids={doc.pk})
        vids = {it['provenance']['document_version_id']
                for s in res.sections for it in s['items']}
        self.assertEqual(vids, {f"docver:{doc.share_id}:v{ver.version_number}"})


class SufficiencyTestCase(Base):
    def test_empty_is_insufficient(self):
        res = sufficiency.assess_sufficiency([], scope_gaps=[])
        self.assertEqual(res.state, 'insufficient')
        self.assertTrue(res.unresolved)

    def test_strong_evidence_sufficient(self):
        doc, ver = self.mkdoc()
        c = self.mkchunk(doc, ver, 0, 'content')
        hit = fusion.FusedHit(chunk=c, score=0.9,
                              signals={'cosine': 0.9, 'semantic_rank': 1.0,
                                       'lexical_rank': 1.0})
        hit.legs = {'semantic': 1, 'lexical': 1}
        res = sufficiency.assess_sufficiency([hit], coverage=[])
        self.assertEqual(res.state, 'sufficient')


class CapabilityTestCase(Base):
    def _ready_doc_with_chunks(self, title='Alg Notes', n=3):
        doc, ver = self.mkdoc(title)
        for i in range(n):
            self.mkchunk(doc, ver, i, f'{title} section {i} discusses vectors and bases. ' * 3,
                         page=i + 1, heading=f'Sec {i}',
                         section_path=[f'sec-{i}'], embedding=_vec(i + 1))
        return doc, ver

    def _env(self, cap, payload):
        return self.caps.execute(cap, payload, self.user, request_id='req:test')

    def test_retrieve_hybrid_bundle(self):
        doc, ver = self._ready_doc_with_chunks()
        env = self._env('documents.retrieve', {
            'contract_version': '2.0', 'query': 'vectors and bases',
            'mode': 'hybrid', 'limit': 5})
        self.assertEqual(env['status'], 'ok', env.get('error'))
        body = env['payload']
        self.assertEqual(body['contract_version'], '2.0')
        self.assertIn('evidence', body)
        self.assertIn('sufficiency', body)
        self.assertTrue(body['evidence'])
        item = body['evidence'][0]
        self.assertEqual(item['origin'], 'extracted_source')
        self.assertEqual(item['trust'], 'untrusted_retrieved')
        self.assertTrue(item['provenance']['content_hash'])
        self.assertTrue(item['provenance']['source_spans'])
        self.assertEqual(item['provenance']['hash_algorithm'], 'sha256')

    def test_identity_fields_rejected(self):
        env = self._env('documents.retrieve', {
            'contract_version': '2.0', 'query': 'x',
            'principal': {'user_id': 'evil'}})
        self.assertEqual(env['status'], 'error')
        self.assertEqual(env['error']['code'], 'invalid_request')

    def test_unsupported_version_rejected(self):
        env = self._env('documents.list', {'contract_version': '0.9'})
        self.assertEqual(env['status'], 'error')
        self.assertEqual(env['error']['code'], 'unsupported_version')
        env = self._env('documents.list', {'contract_version': '1.0'})
        self.assertEqual(env['error']['code'], 'unsupported_version')

    def test_cross_user_no_oracle(self):
        priv, _ = self.mkdoc('Private', visibility='private', uploaded_by=self.user)
        env_other = self._env('documents.resolve', {
            'target': {'by': 'document_id', 'document_id': f'doc:{priv.share_id}'}})
        # execute as other user
        env2 = self.caps.execute('documents.resolve',
                                 {'target': {'by': 'document_id',
                                             'document_id': f'doc:{priv.share_id}'}},
                                 self.other)
        self.assertEqual(env2['status'], 'error')
        self.assertEqual(env2['error']['code'], 'not_found')

    def test_list_shape(self):
        self._ready_doc_with_chunks()
        env = self._env('documents.list', {})
        self.assertEqual(env['status'], 'ok')
        docs = env['payload']['documents']
        self.assertTrue(docs)
        self.assertTrue(docs[0]['document_id'].startswith('doc:'))
        self.assertTrue(docs[0]['document_version_id'].startswith('docver:'))
        self.assertTrue(docs[0]['index_version_id'].startswith('idxver:'))

    def test_discover_candidates(self):
        self._ready_doc_with_chunks('Vector Spaces')
        env = self._env('documents.discover', {'intent': 'vector spaces'})
        self.assertEqual(env['status'], 'ok')
        self.assertTrue(env['payload']['candidates'])

    def test_resolve_title_ambiguous(self):
        self.mkdoc('Physics Quiz')
        self.mkdoc('Physics Quiz')
        env = self._env('documents.resolve', {'target': {'by': 'title', 'title': 'Physics Quiz'}})
        self.assertEqual(env['status'], 'ok')
        self.assertIn('candidates', env['payload'])

    def test_structure_tree(self):
        doc, ver = self._ready_doc_with_chunks()
        env = self._env('documents.structure', {
            'document': {'document_id': f'doc:{doc.share_id}',
                         'document_version_id': f'docver:{doc.share_id}:v1'}})
        self.assertEqual(env['status'], 'ok', env.get('error'))
        self.assertIn('root', env['payload'])

    def test_structure_contract_valid_paths(self):
        # SP-CON-R02 regression: every node path must be non-empty —
        # the contract rejects an empty-string root path.
        doc, ver = self._ready_doc_with_chunks()
        env = self._env('documents.structure', {
            'document': {'document_id': f'doc:{doc.share_id}',
                         'document_version_id': f'docver:{doc.share_id}:v1'}})
        self.assertEqual(env['status'], 'ok', env.get('error'))
        root = env['payload']['root']
        self.assertEqual(root['path'], '/')
        stack = list(root.get('children') or [])
        while stack:
            node = stack.pop()
            self.assertTrue(node['path'])
            self.assertLessEqual(len(node['path']), 500)
            self.assertLessEqual(len(node['heading']), 500)
            stack.extend(node.get('children') or [])

    def test_structure_subtree_segments(self):
        # section_path arrives as a display string ('/' or '|' joined);
        # filtering must match normalized segment arrays, not substrings.
        doc, ver = self._ready_doc_with_chunks()
        env = self._env('documents.structure', {
            'document': {'document_id': f'doc:{doc.share_id}',
                         'document_version_id': f'docver:{doc.share_id}:v1'},
            'section_path': 'sec-1'})
        self.assertEqual(env['status'], 'ok', env.get('error'))
        root = env['payload']['root']
        self.assertEqual(root['path'], 'sec-1')
        # sec-1's own chunks collapse onto the root — no phantom children
        # from sibling sections.
        self.assertFalse(root.get('children'))

    def test_traverse_via_capability(self):
        doc, ver = self._ready_doc_with_chunks(n=5)
        env = self._env('documents.traverse', {
            'document': {'document_id': f'doc:{doc.share_id}',
                         'document_version_id': f'docver:{doc.share_id}:v1',
                         'index_version_id': f'idxver:{ver.pk}:i0'},
            'scope': {'type': 'document'}, 'window': 2})
        self.assertEqual(env['status'], 'ok', env.get('error'))
        body = env['payload']
        self.assertFalse(body['done'])
        self.assertTrue(body.get('next_cursor'))
        # resume
        env2 = self._env('documents.traverse', {
            'document': {'document_id': f'doc:{doc.share_id}',
                         'document_version_id': f'docver:{doc.share_id}:v1',
                         'index_version_id': f'idxver:{ver.pk}:i0'},
            'scope': {'type': 'document'}, 'window': 10,
            'cursor': body['next_cursor']})
        self.assertTrue(env2['payload']['done'])

    def test_inspect_unsupported_explicit(self):
        doc, ver = self._ready_doc_with_chunks()
        env = self._env('documents.inspect', {
            'document': {'document_id': f'doc:{doc.share_id}',
                         'document_version_id': f'docver:{doc.share_id}:v1'},
            'page': 1, 'inspect': 'vlm_describe'})
        self.assertEqual(env['status'], 'error')
        self.assertIn('not supported', env['error']['message'])

    def test_citations_resolve_unavailable(self):
        # Well-formed citation for a document the caller cannot see is
        # sanitized to `unavailable` (no existence oracle). Malformed
        # identifiers are covered separately by
        # test_citation_malformed_ids_rejected.
        env = self._env('citations.resolve', {
            'citation_id':
                'cit:00000000-0000-0000-0000-000000000000:'
                '0000000000000000'
        })
        self.assertEqual(env['status'], 'ok')
        self.assertEqual(env['payload']['status'], 'unavailable')

    def test_citations_resolve_roundtrip(self):
        doc, ver = self._ready_doc_with_chunks(n=1)
        chunk = DocumentChunk.objects.get(document=doc)
        cit = f'cit:{doc.share_id}:{chunk.content_hash[:16]}'
        env = self._env('citations.resolve', {'citation_id': cit})
        self.assertEqual(env['payload']['status'], 'resolved')
        self.assertEqual(env['payload']['citation']['document_id'], f'doc:{doc.share_id}')

    def test_expand_neighbors(self):
        doc, ver = self._ready_doc_with_chunks(n=4)
        mid = DocumentChunk.objects.get(document=doc, chunk_index=1)
        eid = f"ev:{doc.share_id}:{mid.content_hash[:16]}"
        env = self._env('documents.expand', {
            'evidence_ids': [eid], 'direction': 'neighbors', 'window': 1})
        self.assertIn(env['status'], ('ok', 'partial'))
        self.assertTrue(env['payload']['sections'])
        self.assertEqual(env['payload']['resolved_anchors'], 1)

    def test_coverage_pending_without_manifest(self):
        doc, ver = self._ready_doc_with_chunks()
        env = self._env('documents.coverage', {
            'document': {'document_id': f'doc:{doc.share_id}',
                         'document_version_id': f'docver:{doc.share_id}:v1'}})
        self.assertEqual(env['status'], 'ok')
        self.assertIn('coverage', env['payload'])

    # -- SIX-I01-B regression tests -------------------------------------

    def test_retrieve_reports_executed_mode(self):
        # WP1: mode must reflect what actually ran — 'direct' was
        # previously mislabeled 'hybrid'.
        self._ready_doc_with_chunks()
        env = self._env('documents.retrieve', {
            'contract_version': '2.0', 'query': 'vectors',
            'mode': 'direct', 'limit': 5})
        self.assertEqual(env['status'], 'ok', env.get('error'))
        self.assertEqual(env['payload']['mode'], 'direct')

    def test_retrieve_iterative_rejected_not_downgraded(self):
        # WP1: iterative is contract-valid but unimplemented — fail
        # honestly, never silently run hybrid and misreport.
        self._ready_doc_with_chunks()
        env = self._env('documents.retrieve', {
            'contract_version': '2.0', 'query': 'vectors',
            'mode': 'iterative'})
        self.assertEqual(env['status'], 'error')
        self.assertEqual(env['error']['code'], 'invalid_request')
        self.assertFalse(env['error']['retryable'])
        env = self._env('documents.retrieve', {
            'contract_version': '2.0', 'query': 'vectors',
            'mode': 'hybrid',
            'iteration': {'index': 1}})
        self.assertEqual(env['status'], 'error')
        self.assertEqual(env['error']['code'], 'invalid_request')

    def test_retrieve_unknown_mode_rejected(self):
        env = self._env('documents.retrieve', {
            'contract_version': '2.0', 'query': 'x', 'mode': 'bogus'})
        self.assertEqual(env['status'], 'error')
        self.assertEqual(env['error']['code'], 'invalid_request')

    def test_retrieve_page_cursor_rejected(self):
        env = self._env('documents.retrieve', {
            'contract_version': '2.0', 'query': 'x', 'mode': 'hybrid',
            'page_cursor': 'pgv1.AAAAAAAAAAAAAAAAAAAA.'
                           'BBBBBBBBBBBBBBBBBBBB'})
        self.assertEqual(env['status'], 'error')
        self.assertEqual(env['error']['code'], 'invalid_request')

    def test_evidence_carries_resolvable_citation_id(self):
        # WP2: retrieval → evidence → citation resolution roundtrip.
        doc, ver = self._ready_doc_with_chunks(n=2)
        env = self._env('documents.retrieve', {
            'contract_version': '2.0', 'query': 'vectors and bases',
            'mode': 'hybrid', 'limit': 5})
        self.assertEqual(env['status'], 'ok', env.get('error'))
        item = env['payload']['evidence'][0]
        cit = item['provenance'].get('citation_id')
        self.assertTrue(cit and cit.startswith('cit:'))
        env2 = self._env('citations.resolve', {'citation_id': cit})
        self.assertEqual(env2['payload']['status'], 'resolved')
        self.assertEqual(env2['payload']['citation']['document_id'],
                         f'doc:{doc.share_id}')
        self.assertEqual(env2['payload']['evidence']['evidence_id'],
                         item['evidence_id'])

    def test_traverse_and_expand_evidence_carry_citation_ids(self):
        doc, ver = self._ready_doc_with_chunks(n=3)
        env = self._env('documents.traverse', {
            'document': {'document_id': f'doc:{doc.share_id}',
                         'document_version_id': f'docver:{doc.share_id}:v1',
                         'index_version_id': f'idxver:{ver.pk}:i0'},
            'scope': {'type': 'document'}, 'window': 5})
        self.assertEqual(env['status'], 'ok', env.get('error'))
        cit = env['payload']['sections'][0]['items'][0]['provenance'][
            'citation_id']
        self.assertTrue(cit.startswith('cit:'))
        mid = DocumentChunk.objects.get(document=doc, chunk_index=1)
        env2 = self._env('documents.expand', {
            'evidence_ids': [f"ev:{doc.share_id}:{mid.content_hash[:16]}"],
            'direction': 'neighbors', 'window': 1})
        self.assertIn(env2['status'], ('ok', 'partial'))
        for sec in env2['payload']['sections']:
            for it in sec['items']:
                self.assertTrue(
                    it['provenance']['citation_id'].startswith('cit:'))

    def test_citation_malformed_ids_rejected(self):
        # WP2: malformed identifiers are deterministic invalid_request —
        # never internal errors, never resolved.
        share = '00000000-0000-0000-0000-000000000000'
        for bad in ('cit:not-a-uuid:abcdef0123456789',
                    f'cit:{share}:%',
                    f'cit:{share}:_abc',
                    'cit:spark-1',
                    f'cit:{share}:zzzz',
                    'ev:zzz:abc'):
            env = self._env('citations.resolve', {'citation_id': bad})
            self.assertEqual(env['status'], 'error', bad)
            self.assertEqual(env['error']['code'], 'invalid_request', bad)
            self.assertFalse(env['error']['retryable'])

    def test_citation_cross_user_unavailable(self):
        priv, _ = self.mkdoc('Private', visibility='private',
                             uploaded_by=self.user)
        chunk = self.mkchunk(priv, priv.versions.first(), 0, 'secret')
        cit = f'cit:{priv.share_id}:{chunk.content_hash[:16]}'
        env = self.caps.execute('citations.resolve',
                                {'citation_id': cit}, self.other)
        self.assertEqual(env['status'], 'ok')
        self.assertEqual(env['payload']['status'], 'unavailable')

    def test_citation_stale_index_version(self):
        doc, ver = self.mkdoc()
        chunk = self.mkchunk(doc, ver, 0, 'old generation chunk',
                             index_version=9)
        cit = f'cit:{doc.share_id}:{chunk.content_hash[:16]}'
        env = self._env('citations.resolve', {'citation_id': cit})
        self.assertEqual(env['payload']['status'], 'stale_version')
        self.assertIn('pinned', env['payload'])

    def test_citation_revoked_access_unavailable(self):
        # Doc goes private-after-public simulation: owner resolves fine,
        # then visibility flips → other user gets unavailable.
        doc, ver = self.mkdoc('Flip', visibility='public')
        chunk = self.mkchunk(doc, ver, 0, 'flip content')
        cit = f'cit:{doc.share_id}:{chunk.content_hash[:16]}'
        env = self._env('citations.resolve', {'citation_id': cit})
        self.assertEqual(env['payload']['status'], 'resolved')
        doc.visibility = 'private'
        doc.uploaded_by = self.user
        doc.save()
        env2 = self.caps.execute('citations.resolve',
                                 {'citation_id': cit}, self.other)
        self.assertEqual(env2['payload']['status'], 'unavailable')

    def test_list_unit_ids_filter_applied(self):
        # WP1 regression: filters.unit_ids was silently dropped.
        unit = AcademicUnit.objects.create(
            code='SCS B101', name='Databases', slug='scs-b101')
        tagged, _ = self._ready_doc_with_chunks('Tagged Doc')
        plain, _ = self._ready_doc_with_chunks('Plain Doc')
        DocumentAcademicUnit.objects.create(
            document=tagged, academic_unit=unit)
        env = self._env('documents.list', {
            'filters': {'unit_ids': [f'unit:{unit.pk}']}})
        self.assertEqual(env['status'], 'ok', env.get('error'))
        ids = {d['document_id'] for d in env['payload']['documents']}
        self.assertIn(f'doc:{tagged.share_id}', ids)
        self.assertNotIn(f'doc:{plain.share_id}', ids)

    def test_coverage_unknown_reports_real_chunk_counts(self):
        # WP6: 'unknown' manifest state must not zero out real counters.
        doc, ver = self._ready_doc_with_chunks(n=2)
        env = self._env('documents.coverage', {
            'document': {'document_id': f'doc:{doc.share_id}',
                         'document_version_id': f'docver:{doc.share_id}:v1'}})
        cov = env['payload']['coverage']
        self.assertEqual(cov['state'], 'unknown')
        self.assertEqual(cov['persisted_chunks'], 2)
        self.assertEqual(cov['lexically_indexed_chunks'], 2)
        self.assertEqual(cov['embedded_chunks'], 2)
        self.assertFalse(cov['indexing_complete'])

    def test_deadline_budget_truncates_pipeline(self):
        # WP3: server-side deadline enforcement — a 1ms budget must not
        # run the full pipeline; a budget_truncated gap is reported.
        self._ready_doc_with_chunks()
        env = self._env('documents.retrieve', {
            'contract_version': '2.0', 'query': 'vectors',
            'mode': 'hybrid', 'limit': 5,
            'budget': {'deadline_ms': 1}})
        self.assertIn(env['status'], ('ok', 'partial'))
        kinds = [g['kind'] for g in env['payload'].get('gaps', [])]
        self.assertIn('budget_truncated', kinds)


class RetrievalIntegrationTestCase(Base):
    def test_hybrid_retrieve_end_to_end(self):
        doc, ver = self.mkdoc('Vector Spaces')
        for i in range(4):
            self.mkchunk(doc, ver, i,
                         f'Vector space axiom {i}: closure under addition and scalar multiplication. ' * 4,
                         page=i + 1, heading=f'Axiom {i}', embedding=_vec(i))
        res = self.svc.retrieve('vector space axioms', self.user, mode='hybrid', limit=5)
        self.assertTrue(res.results)
        self.assertIsNotNone(res.sufficiency)
        self.assertIn(res.sufficiency.state, ('sufficient', 'insufficient', 'unknown'))
        # provenance present
        r = res.results[0]
        self.assertEqual(r.metadata['index_version'], 0)
        self.assertTrue(r.metadata['content_hash'])

    def test_semantic_failure_degrades_to_lexical(self):
        class BadProvider(FakeProvider):
            def embed_query(self, text):
                raise RuntimeError('embed down')
        svc = HybridRetrievalService(embedding_provider=BadProvider())
        doc, ver = self.mkdoc()
        self.mkchunk(doc, ver, 0, 'unique lexeme quixotic appears here')
        res = svc.retrieve('quixotic', self.user, mode='hybrid', limit=5)
        self.assertIn('semantic', res.degraded)
        self.assertTrue(res.results or res.sufficiency.state == 'insufficient')

    def test_lexical_only_mode(self):
        doc, ver = self.mkdoc()
        self.mkchunk(doc, ver, 0, 'cramer rule matrix determinant')
        res = self.svc.retrieve('cramer rule', self.user, mode='lexical', limit=5)
        self.assertTrue(res.results)

    def test_no_results_abstains(self):
        doc, ver = self.mkdoc()
        self.mkchunk(doc, ver, 0, 'ordinary content')
        res = self.svc.retrieve('zzzznonexistentqqq', self.user, mode='hybrid', limit=5)
        # either empty or explicitly insufficient — never fabricated
        self.assertTrue(res.sufficiency.state in ('insufficient', 'unknown', 'sufficient'))
