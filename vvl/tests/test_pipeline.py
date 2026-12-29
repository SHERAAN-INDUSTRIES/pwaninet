"""Phase-2 pipeline tests — intake, extraction, OCR, normalization,
orchestration, failure/recovery, Spark handoff.

Stages are executed synchronously through ``pipeline.runner.execute_stage``
(no broker required); Celery task wiring is covered separately.
"""

import io
import json
import os
import tempfile
from datetime import timedelta
from unittest import mock

from django.contrib.auth import get_user_model
from django.test import TestCase, TransactionTestCase, override_settings
from django.utils import timezone
from rest_framework.authtoken.models import Token
from rest_framework.test import APIClient
from users.models import ServiceAccount

from vvl import processing, services, storage
from vvl.ids import mint_version_id
from vvl.models import (VvlCanonicalDocument, VvlDerivedArtifact,
                        VvlDocument, VvlDocumentVersion, VvlMetadataAssertion,
                        VvlOriginalFile, VvlOutboxEvent,
                        VvlProcessingRun, VvlProcessingStageRun,
                        VvlSparkIngestionState)
from vvl.pipeline import detect, runner
from vvl.pipeline.stages import STAGES
from vvl.tasks import run_stage as run_stage_task
from vvl.tests import pipeline_fixtures as fx

User = get_user_model()


def _upload(data: bytes, name: str):
    f = io.BytesIO(data)
    f.name = name
    return f


class PipelineBase(TestCase):
    """Shared harness: tmp media root + document helpers."""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls._tmp = tempfile.TemporaryDirectory(prefix='vvl-test-')

    @classmethod
    def tearDownClass(cls):
        cls._tmp.cleanup()
        super().tearDownClass()

    def setUp(self):
        self._media_override = override_settings(
            MEDIA_ROOT=self._tmp.name)
        self._media_override.enable()
        storage.reset_storage_cache()
        self.user = User.objects.create_user(
            username='pipe-owner', email='p@example.com', password='x')
        self.doc = services.create_document(
            title='Pipe Doc', owner=self.user, visibility='private')

    def tearDown(self):
        self._media_override.disable()

    def make_version(self, data: bytes, name: str) -> VvlDocumentVersion:
        return services.create_version(
            self.doc, files=[_upload(data, name)], created_by=self.user)

    def run_all(self, version, *, from_stage=None) -> VvlProcessingRun:
        with mock.patch('vvl.processing._enqueue'):
            if from_stage:
                run = processing.retry_processing(version,
                                                  from_stage=from_stage)
            else:
                run = processing.start_processing(version)
        for stage in STAGES:
            sr = VvlProcessingStageRun.objects.get(run=run, stage=stage)
            if sr.status in (VvlProcessingStageRun.Status.SUCCEEDED,
                             VvlProcessingStageRun.Status.SKIPPED):
                continue
            runner.execute_stage(run.pk, stage)
        run.refresh_from_db()
        return run

    def stage_status(self, run, stage):
        return VvlProcessingStageRun.objects.get(run=run, stage=stage)


# ---------------------------------------------------------------------------
# WP-B: intake / detection
# ---------------------------------------------------------------------------

class IntakeDetectionTest(TestCase):
    def test_pdf_detected_by_content(self):
        insp = detect.inspect_bytes('evil.exe', fx.pdf_bytes())
        self.assertTrue(insp.ok)
        self.assertEqual(insp.family, 'pdf')
        self.assertEqual(insp.detected_mime, 'application/pdf')

    def test_spoofed_extension_warns_not_rejects(self):
        insp = detect.inspect_bytes('photo.png', fx.pdf_bytes())
        self.assertTrue(insp.ok)
        self.assertTrue(any('extension' in w for w in insp.warnings))

    def test_executable_rejected(self):
        insp = detect.inspect_bytes('tool.exe', fx.exe_bytes())
        self.assertFalse(insp.ok)
        self.assertEqual(insp.error_code, 'unsupported_format')

    def test_validate_upload_raises_on_bad(self):
        with self.assertRaises(detect.IntakeError) as cm:
            detect.validate_upload([_upload(fx.exe_bytes(), 'a.exe')])
        self.assertEqual(cm.exception.code, 'unsupported_format')

    def test_validate_upload_accepts(self):
        verdicts = detect.validate_upload(
            [_upload(fx.pdf_bytes(), 'ok.pdf')])
        self.assertEqual(len(verdicts), 1)
        self.assertTrue(verdicts[0].ok)

    def test_empty_file_rejected(self):
        insp = detect.inspect_bytes('e.pdf', b'')
        self.assertEqual(insp.error_code, 'empty_file')

    def test_doc_ole_explicit_unsupported(self):
        # OLE2 magic D0 CF 11 E0 — legacy .doc
        ole = b'\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1' + b'\x00' * 512
        insp = detect.inspect_bytes('old.doc', ole)
        self.assertFalse(insp.ok)
        self.assertEqual(insp.error_code, 'unsupported_format')


# ---------------------------------------------------------------------------
# WP-C/D: extraction + OCR per format
# ---------------------------------------------------------------------------

class FormatExtractionTest(PipelineBase):
    def _extract_only(self, data, name):
        version = self.make_version(data, name)
        run = self.run_all(version)
        return version, run

    def test_pdf_end_to_end_ready(self):
        version, run = self._extract_only(fx.pdf_bytes(table=True), 'doc.pdf')
        version.refresh_from_db()
        self.assertEqual(run.status, VvlProcessingRun.Status.SUCCEEDED)
        self.assertEqual(version.status,
                         VvlDocumentVersion.Status.READY)
        canon = VvlCanonicalDocument.objects.get(version=version)
        doc = canon.canonical_json
        self.assertEqual(doc['schema'], 'vvl-canonical/1.0')
        self.assertGreaterEqual(doc['document']['page_count'], 1)
        self.assertTrue(doc['elements'])
        types = {e['element_type'] for e in doc['elements']}
        self.assertIn('heading', types)
        self.assertIn('paragraph', types)
        # every element has valid provenance enums
        for el in doc['elements']:
            prov = el['provenance']
            self.assertIn(prov['source_kind'],
                          {'native_text', 'ocr', 'vlm', 'formula_recon',
                           'table_struct', 'student_provided', 'unknown'})
            self.assertTrue(el['content_hash'].startswith('sha256:'))

    def test_docx_extraction(self):
        version, run = self._extract_only(fx.docx_bytes(), 'doc.docx')
        self.assertEqual(run.status, VvlProcessingRun.Status.SUCCEEDED)
        canon = VvlCanonicalDocument.objects.get(version=version)
        texts = ' '.join(e['text'] for e in canon.canonical_json['elements'])
        self.assertIn('Docx Heading One', texts)
        self.assertIn('paragraph inside the docx', texts)
        self.assertTrue(any(e['element_type'] == 'table'
                            for e in canon.canonical_json['elements']))

    def test_pptx_extraction(self):
        version, run = self._extract_only(fx.pptx_bytes(), 'deck.pptx')
        self.assertEqual(run.status, VvlProcessingRun.Status.SUCCEEDED)
        canon = VvlCanonicalDocument.objects.get(version=version)
        pages = canon.canonical_json['pages']
        self.assertEqual(len(pages), 2)  # two slides
        texts = ' '.join(e['text'] for e in canon.canonical_json['elements'])
        self.assertIn('Slide Title', texts)
        self.assertIn('Content slide text', texts)

    def test_xlsx_extraction(self):
        version, run = self._extract_only(fx.xlsx_bytes(), 'data.xlsx')
        self.assertEqual(run.status, VvlProcessingRun.Status.SUCCEEDED)
        canon = VvlCanonicalDocument.objects.get(version=version)
        pages = canon.canonical_json['pages']
        self.assertEqual(len(pages), 2)  # two sheets
        texts = ' '.join(e['text'] for e in canon.canonical_json['elements'])
        self.assertIn('alice', texts)
        self.assertIn('Notes', texts)

    def test_txt_html_csv(self):
        for data, name in ((fx.txt_bytes(), 'a.txt'),
                           (fx.html_bytes(), 'a.html'),
                           (fx.csv_bytes(), 'a.csv')):
            with self.subTest(name=name):
                doc = services.create_document(title=name)
                version = services.create_version(
                    doc, files=[_upload(data, name)])
                with mock.patch('vvl.processing._enqueue'):
                    run = processing.start_processing(version)
                for stage in STAGES:
                    runner.execute_stage(run.pk, stage)
                run.refresh_from_db()
                self.assertEqual(run.status,
                                 VvlProcessingRun.Status.SUCCEEDED)
                canon = VvlCanonicalDocument.objects.get(version=version)
                self.assertTrue(canon.canonical_json['elements'])

    def test_image_ocr_pipeline(self):
        version = self.make_version(fx.png_bytes('HELLO VVL 42'), 'scan.png')
        run = self.run_all(version)
        version.refresh_from_db()
        self.assertEqual(run.status, VvlProcessingRun.Status.SUCCEEDED)
        canon = VvlCanonicalDocument.objects.get(version=version).canonical_json
        texts = ' '.join(e['text'] for e in canon['elements'])
        self.assertIn('HELLO', texts.upper())
        # OCR provenance honesty
        ocr_els = [e for e in canon['elements']
                   if e['provenance']['source_kind'] == 'ocr']
        self.assertTrue(ocr_els)
        self.assertIn(ocr_els[0]['provenance']['extraction_quality'],
                      {'ocr_high', 'ocr_low'})
        eq = canon['extraction_quality']
        self.assertGreater(eq['pages']['ocr_only'], 0)

    def test_scanned_pdf_ocr(self):
        version = self.make_version(
            fx.image_only_pdf_bytes('SCAN PAGE TEXT'), 'scan.pdf')
        run = self.run_all(version)
        version.refresh_from_db()
        self.assertEqual(run.status, VvlProcessingRun.Status.SUCCEEDED)
        canon = VvlCanonicalDocument.objects.get(version=version).canonical_json
        texts = ' '.join(e['text'] for e in canon['elements'])
        self.assertIn('SCAN', texts.upper())
        self.assertTrue(any(
            e['provenance']['source_kind'] == 'ocr'
            for e in canon['elements']))

    def test_unsupported_format_fails_run(self):
        version = self.make_version(fx.exe_bytes(), 'evil.exe')
        with mock.patch('vvl.processing._enqueue'):
            run = processing.start_processing(version)
        with self.assertRaises(Exception):
            runner.execute_stage(run.pk, 'identify')
        run.refresh_from_db()
        self.assertEqual(run.status, VvlProcessingRun.Status.FAILED)
        version.refresh_from_db()
        self.assertEqual(version.status, VvlDocumentVersion.Status.FAILED)
        # failed event emitted through outbox
        self.assertTrue(VvlOutboxEvent.objects.filter(
            aggregate_version_id__endswith=str(version.pk),
            event_type='document.version.failed').exists())

    def test_corrupt_pdf_fails(self):
        version = self.make_version(fx.corrupt_bytes(), 'bad.pdf')
        with mock.patch('vvl.processing._enqueue'):
            run = processing.start_processing(version)
        # identify passes (magic sees %PDF), extract must fail terminally
        for stage in STAGES[:5]:
            try:
                runner.execute_stage(run.pk, stage)
            except Exception:
                pass
        run.refresh_from_db()
        self.assertIn(run.status,
                      (VvlProcessingRun.Status.FAILED,
                       VvlProcessingRun.Status.RUNNING,
                       VvlProcessingRun.Status.PENDING))
        # either way it must NOT be ready
        version.refresh_from_db()
        self.assertNotEqual(version.status,
                            VvlDocumentVersion.Status.READY)


# ---------------------------------------------------------------------------
# WP-G: orchestration semantics
# ---------------------------------------------------------------------------

class OrchestrationTest(PipelineBase):
    def test_idempotent_stage_execution(self):
        version = self.make_version(fx.pdf_bytes(), 'idem.pdf')
        with mock.patch('vvl.processing._enqueue'):
            run = processing.start_processing(version)
        runner.execute_stage(run.pk, 'identify')
        sr = self.stage_status(run, 'identify')
        first_finished = sr.finished_at
        # second execution is a no-op
        result = runner.execute_stage(run.pk, 'identify')
        self.assertTrue(result.get('idempotent'))
        sr.refresh_from_db()
        self.assertEqual(sr.finished_at, first_finished)

    def test_start_processing_idempotent(self):
        version = self.make_version(fx.pdf_bytes(), 'x.pdf')
        with mock.patch('vvl.processing._enqueue') as enq:
            r1 = processing.start_processing(version)
            r2 = processing.start_processing(version)
        self.assertEqual(r1.pk, r2.pk)
        self.assertEqual(VvlProcessingRun.objects.filter(
            version=version).count(), 1)
        self.assertEqual(VvlProcessingStageRun.objects.filter(
            run=r1).count(), len(STAGES))
        enq.assert_called_once()

    def test_retry_processing_resumes(self):
        version = self.make_version(fx.pdf_bytes(), 'retry.pdf')
        with mock.patch('vvl.processing._enqueue'):
            run = processing.start_processing(version)
        for stage in STAGES[:3]:  # identify, validate, ingest
            runner.execute_stage(run.pk, stage)
        # simulate failure at extract
        sr = self.stage_status(run, 'extract')
        sr.status = VvlProcessingStageRun.Status.FAILED
        sr.save()
        run.status = VvlProcessingRun.Status.FAILED
        run.save()
        version.status = VvlDocumentVersion.Status.FAILED
        version.save()

        with mock.patch('vvl.processing._enqueue'):
            run2 = processing.retry_processing(version,
                                               from_stage='preprocess')
        # stages before preprocess cloned as succeeded
        for stage in ('identify', 'validate', 'ingest'):
            sr2 = self.stage_status(run2, stage)
            self.assertEqual(sr2.status,
                             VvlProcessingStageRun.Status.SUCCEEDED)
        # finish the rest
        for stage in STAGES:
            sr = self.stage_status(run2, stage)
            if sr.status in (VvlProcessingStageRun.Status.SUCCEEDED,
                             VvlProcessingStageRun.Status.SKIPPED):
                continue
            runner.execute_stage(run2.pk, stage)
        run2.refresh_from_db()
        version.refresh_from_db()
        self.assertEqual(run2.status, VvlProcessingRun.Status.SUCCEEDED)
        self.assertEqual(version.status,
                         VvlDocumentVersion.Status.READY)

    def test_stage_failure_retryable_then_terminal(self):
        data = fx.pdf_bytes()
        version = self.make_version(data, 'fail.pdf')
        with mock.patch('vvl.processing._enqueue'):
            run = processing.start_processing(version)
        runner.execute_stage(run.pk, 'identify')
        runner.execute_stage(run.pk, 'validate')
        # storage failure at ingest: original object deleted post-validate
        of = version.original_files.get()
        storage.get_storage().delete(of.storage_key)
        with self.assertRaises(runner.RetryableStageError):
            runner.execute_stage(run.pk, 'ingest')
        sr = self.stage_status(run, 'ingest')
        self.assertEqual(sr.status, VvlProcessingStageRun.Status.PENDING)
        self.assertEqual(sr.attempt_count, 1)
        # restore → retry succeeds
        backend = storage.get_storage()
        backend.save(of.storage_key, io.BytesIO(data))
        runner.execute_stage(run.pk, 'ingest')
        sr.refresh_from_db()
        self.assertEqual(sr.status, VvlProcessingStageRun.Status.SUCCEEDED)

    def test_duplicate_content_separate_identities(self):
        data = fx.pdf_bytes()
        v1 = self.make_version(data, 'same.pdf')
        v2 = self.make_version(data, 'same.pdf')
        self.assertNotEqual(v1.pk, v2.pk)
        self.assertEqual(v1.source_files_hash, v2.source_files_hash)
        # both process independently to READY
        with mock.patch('vvl.processing._enqueue'):
            r1 = processing.start_processing(v1)
            r2 = processing.start_processing(v2)
        for run in (r1, r2):
            for stage in STAGES:
                runner.execute_stage(run.pk, stage)
        v1.refresh_from_db()
        v2.refresh_from_db()
        self.assertEqual(v1.status, VvlDocumentVersion.Status.READY)
        self.assertEqual(v2.status, VvlDocumentVersion.Status.READY)


# ---------------------------------------------------------------------------
# WP-H: completion, events, Spark handoff
# ---------------------------------------------------------------------------

class CompletionTest(PipelineBase):
    def test_ready_emits_event_and_ingestion_state(self):
        version = self.make_version(fx.pdf_bytes(), 'ready.pdf')
        run = self.run_all(version)
        version.refresh_from_db()
        self.assertEqual(version.status,
                         VvlDocumentVersion.Status.READY)
        self.assertTrue(version.canonical_document_hash.startswith(
            'sha256:'))
        self.assertTrue(VvlSparkIngestionState.objects.filter(
            version=version,
            ack_status=VvlSparkIngestionState.AckStatus.ANNOUNCED).exists())
        ev = VvlOutboxEvent.objects.get(
            aggregate_version_id__endswith=str(version.pk),
            event_type='document.version.ready')
        self.assertEqual(ev.lane, 'content')
        self.assertEqual(ev.payload['eligibility'], 'spark')

    def test_artifacts_stored_with_checksums(self):
        version = self.make_version(fx.pdf_bytes(table=True), 'art.pdf')
        self.run_all(version)
        arts = VvlDerivedArtifact.objects.filter(version=version)
        kinds = {a.kind for a in arts}
        self.assertIn(VvlDerivedArtifact.Kind.EXTRACTED_TEXT, kinds)
        self.assertIn(VvlDerivedArtifact.Kind.CANONICAL_JSON, kinds)
        for a in arts:
            self.assertTrue(a.checksum.startswith('sha256:'))
            self.assertTrue(storage.get_storage().exists(a.storage_key))

    def test_metadata_assertions_unverified(self):
        version = self.make_version(fx.docx_bytes(), 'meta.docx')
        self.run_all(version)
        assertions = VvlMetadataAssertion.objects.filter(version=version)
        self.assertTrue(assertions.exists())
        for a in assertions:
            self.assertEqual(
                a.verification_status,
                VvlMetadataAssertion.VerificationStatus.UNVERIFIED)
        # docx core title captured as candidate
        self.assertTrue(assertions.filter(field='title').exists())

    def test_stage_history_recorded(self):
        version = self.make_version(fx.pdf_bytes(), 'hist.pdf')
        run = self.run_all(version)
        stages = {sr.stage: sr.status for sr in run.stage_runs.all()}
        for stage in STAGES:
            self.assertIn(stage, stages)
        self.assertEqual(stages['finalize'],
                         VvlProcessingStageRun.Status.SUCCEEDED)
        # extraction_quality populated in canonical doc
        canon = VvlCanonicalDocument.objects.get(version=version)
        eq = canon.canonical_json['extraction_quality']
        self.assertIn('page_outcomes', eq)
        self.assertIn('adapter', eq)


# ---------------------------------------------------------------------------
# Celery task wiring
# ---------------------------------------------------------------------------

class TaskWiringTest(PipelineBase):
    def test_run_stage_task_executes_and_chains(self):
        version = self.make_version(fx.pdf_bytes(), 'task.pdf')
        with mock.patch('vvl.processing._enqueue'):
            run = processing.start_processing(version)
        with mock.patch.object(run_stage_task, 'delay') as delay:
            res = run_stage_task.apply(args=[run.pk, 'identify'])
        self.assertEqual(res.get()['status'], 'succeeded')
        delay.assert_called_once_with(run.pk, 'validate')

    def test_run_stage_task_idempotent_redelivery(self):
        version = self.make_version(fx.pdf_bytes(), 'task2.pdf')
        with mock.patch('vvl.processing._enqueue'):
            run = processing.start_processing(version)
        runner.execute_stage(run.pk, 'identify')
        with mock.patch.object(run_stage_task, 'delay') as delay:
            res = run_stage_task.apply(args=[run.pk, 'identify'])
        self.assertTrue(res.get().get('idempotent'))
        delay.assert_called_once_with(run.pk, 'validate')


# ---------------------------------------------------------------------------
# WP-C: durable auto-trigger — create_version → run → stages → READY → ack
# ---------------------------------------------------------------------------

@override_settings(VVL_SPARK_ENABLED=True,
                   VVL_SPARK_SERVICE_ACCOUNTS='spark-cli')
class AutoTriggerEndToEndTest(TransactionTestCase):
    """TransactionTestCase (real commits) so the on_commit hook fires —
    exactly the production path."""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls._tmp = tempfile.TemporaryDirectory(prefix='vvl-e2e-')

    @classmethod
    def tearDownClass(cls):
        cls._tmp.cleanup()
        super().tearDownClass()

    def setUp(self):
        self._media_override = override_settings(MEDIA_ROOT=self._tmp.name)
        self._media_override.enable()
        storage.reset_storage_cache()
        self.user = User.objects.create_user(
            username='e2e-owner', email='e@x.com', password='x')
        svc_user = User.objects.create_user(
            username='spark_svc_e2e', password=None)
        svc_user.set_unusable_password()
        svc_user.save()
        ServiceAccount.objects.create(
            user=svc_user, name='spark-cli', is_active=True)
        self.svc_token = Token.objects.create(user=svc_user)
        self.doc = services.create_document(
            title='E2E Doc', owner=self.user, visibility='private')

    def tearDown(self):
        self._media_override.disable()

    def test_create_version_auto_processes_to_spark_ack(self):
        data = fx.pdf_bytes()
        f = io.BytesIO(data)
        f.name = 'e2e.pdf'
        # on_commit fires inside create_version's atomic exit → real run
        with mock.patch('vvl.processing._enqueue') as enq:
            version = services.create_version(
                self.doc, files=[f], created_by=self.user)

        run = VvlProcessingRun.objects.get(version=version)
        self.assertEqual(run.status, VvlProcessingRun.Status.PENDING)
        self.assertEqual(
            VvlProcessingStageRun.objects.filter(run=run).count(),
            len(STAGES))
        enq.assert_called_once_with(run.pk, 'identify')

        # idempotent: an explicit second start returns the same run
        with mock.patch('vvl.processing._enqueue'):
            self.assertEqual(
                processing.start_processing(version).pk, run.pk)

        for stage in STAGES:
            runner.execute_stage(run.pk, stage)
        run.refresh_from_db()
        version.refresh_from_db()
        self.assertEqual(run.status, VvlProcessingRun.Status.SUCCEEDED)
        self.assertEqual(version.status,
                         VvlDocumentVersion.Status.READY)
        self.assertTrue(VvlDerivedArtifact.objects.filter(
            version=version).exists())
        self.assertTrue(VvlOutboxEvent.objects.filter(
            aggregate_version_id__endswith=str(version.pk),
            event_type='document.version.ready').exists())
        self.assertTrue(VvlSparkIngestionState.objects.filter(
            version=version,
            ack_status=VvlSparkIngestionState.AckStatus.ANNOUNCED).exists())

        # Spark acknowledges ingestion through the real API path
        r = APIClient().post(
            '/api/v1/vvl/spark/ingestion/ack/',
            {
                'document_version_id': mint_version_id(version.pk),
                'canonical_document_hash':
                    version.canonical_document_hash,
                'index_version_id': 'idxver:spark.e2e',
                'status': 'complete',
                'indexed_elements': 5, 'chunks': 2, 'embedded_chunks': 2,
                'failed_embeddings': 0,
                'indexed_at': '2026-12-28T00:00:00Z',
            }, format='json',
            HTTP_AUTHORIZATION=f'Token {self.svc_token.key}')
        self.assertEqual(200, r.status_code, r.content)
        st = VvlSparkIngestionState.objects.get(
            version=version, index_version_id='idxver:spark.e2e')
        self.assertEqual(VvlSparkIngestionState.AckStatus.ACKED,
                         st.ack_status)

    def test_sweep_recovers_orphaned_pending_run(self):
        """Enqueue lost (broker down at create) → sweep re-enqueues."""
        f = io.BytesIO(fx.txt_bytes())
        f.name = 'lost.txt'
        # _enqueue patched → run created but no broker message sent
        with mock.patch('vvl.processing._enqueue'):
            version = services.create_version(
                self.doc, files=[f], created_by=self.user)
        run = VvlProcessingRun.objects.get(version=version)
        # force the run stale
        VvlProcessingRun.objects.filter(pk=run.pk).update(
            created_at=timezone.now() - timedelta(hours=2))
        with mock.patch('vvl.tasks.run_stage.delay') as delay:
            runner.sweep_stuck_runs(stale_seconds=60)
        delay.assert_called_once_with(run.pk, 'identify')


class SectionHierarchyRegressionTest(TestCase):
    """WP-F5: PDF heading levels mis-parented chapters 9-17 under
    'Disclaimer' in doc:vvl.3. Chapter-numbered headings must derive as
    top-level sections regardless of their reported level."""

    def _el(self, eid, order, page, etype, text, level=None):
        el = {
            'element_id': eid,
            'element_type': etype,
            'reading_order': order,
            'page_number': page,
            'text': text,
            'content_hash': 'sha256:' + '0' * 64,
            'provenance': {'extraction_quality': 'verified'},
        }
        if level is not None:
            el['level'] = level
        return el

    def test_chapter_headings_become_top_level(self):
        from vvl.pipeline.structure import _derive_sections
        elements = [
            self._el('e1', 1, 42, 'heading', 'Disclaimer', level=1),
            self._el('e2', 2, 42, 'paragraph', 'disclaimer body text'),
            self._el('e3', 3, 56, 'heading',
                     'Chapter 13 Summary : 12. Own a Motorcycle', level=3),
            self._el('e4', 4, 56, 'paragraph', 'motorcycle summary text'),
            self._el('e5', 5, 60, 'heading',
                     'Chapter 14 Summary : 13. Master Violence', level=3),
            self._el('e6', 6, 60, 'paragraph', 'violence summary text'),
        ]
        sections = _derive_sections(elements)
        by_title = {s['title']: s for s in sections}
        ch13 = by_title['Chapter 13 Summary : 12. Own a Motorcycle']
        ch14 = by_title['Chapter 14 Summary : 13. Master Violence']
        # Chapters are siblings — neither is parented under Disclaimer.
        self.assertIsNone(ch13['parent_section_id'])
        self.assertIsNone(ch14['parent_section_id'])
        self.assertEqual(ch13['level'], 1)
        self.assertEqual(ch14['level'], 1)
        # Member elements bind to their own chapter section.
        self.assertEqual(elements[3]['section_id'], ch13['section_id'])
        self.assertEqual(elements[5]['section_id'], ch14['section_id'])

    def test_non_chapter_headings_keep_reported_levels(self):
        from vvl.pipeline.structure import _derive_sections
        elements = [
            self._el('e1', 1, 1, 'heading', 'Part One', level=1),
            self._el('e2', 2, 1, 'heading', 'Overview', level=2),
            self._el('e3', 3, 1, 'paragraph', 'body'),
        ]
        sections = _derive_sections(elements)
        overview = next(s for s in sections if s['title'] == 'Overview')
        self.assertEqual(overview['level'], 2)
        self.assertIsNotNone(overview['parent_section_id'])
