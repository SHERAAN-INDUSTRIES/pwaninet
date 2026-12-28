"""VVL processing orchestration — Phase-2 pipeline entry points.

``start_processing(version)`` is the seam between Phase-1 document
management (``services.create_version``) and the S0–S10 pipeline: it
creates the ``VvlProcessingRun`` + stage rows and enqueues the first
stage on ``vvl_queue``. Nothing here runs extraction synchronously in a
request path.

``retry_processing(version, from_stage=…)`` recovers a FAILED version
without re-upload: a new run is created; when ``from_stage`` is given,
checkpoints of already-succeeded stages are cloned so execution resumes
at that stage (processing spec §4 / §8).
"""

import logging

from django.db import transaction
from django.utils import timezone

from .models import (VvlDocumentVersion, VvlProcessingCheckpoint,
                     VvlProcessingRun, VvlProcessingStageRun)
from .pipeline.stages import PIPELINE_VERSION, STAGES

logger = logging.getLogger('vvl.processing')

_ACTIVE_RUN_STATUSES = (
    VvlProcessingRun.Status.PENDING, VvlProcessingRun.Status.RUNNING)


def _active_run(version) -> VvlProcessingRun | None:
    return (VvlProcessingRun.objects
            .filter(version=version, status__in=_ACTIVE_RUN_STATUSES)
            .order_by('-id').first())


def start_processing(version: VvlDocumentVersion,
                     *, created_by=None) -> VvlProcessingRun:
    """Create a processing run for ``version`` and enqueue stage 1.

    Idempotent: returns the existing active run when one exists.
    """
    existing = _active_run(version)
    if existing is not None:
        return existing

    last = (VvlProcessingRun.objects.filter(version=version)
            .order_by('-id').first())
    attempt = (last.id + 1) if last else 1
    idempotency_key = f'proc:{version.pk}:{attempt}'

    with transaction.atomic():
        run = VvlProcessingRun.objects.create(
            version=version,
            pipeline_version=PIPELINE_VERSION,
            idempotency_key=idempotency_key,
            status=VvlProcessingRun.Status.PENDING,
        )
        for stage in STAGES:
            VvlProcessingStageRun.objects.create(run=run, stage=stage)
        version.status = VvlDocumentVersion.Status.PROCESSING
        version.save(update_fields=['status'])
        doc = version.document
        if doc.status != doc.LifecycleStatus.READY:
            doc.status = doc.LifecycleStatus.PROCESSING
            doc.save(update_fields=['status', 'updated_at'])

    try:
        _enqueue(run.pk, STAGES[0])
    except Exception:  # noqa: BLE001 — broker down must not fail intake
        logger.exception('vvl enqueue failed run=%s stage=%s — run left '
                         'PENDING for sweep_stuck_runs recovery',
                         run.pk, STAGES[0])
    logger.info('vvl processing started run=%s version=%s',
                run.pk, version.pk)
    return run


def _enqueue(run_id: int, stage: str):
    from .tasks import run_stage
    run_stage.delay(run_id, stage)


def retry_processing(version: VvlDocumentVersion, *,
                     from_stage: str | None = None,
                     created_by=None) -> VvlProcessingRun:
    """Start a new run for a FAILED/PENDING version.

    ``from_stage``: resume point — earlier stages are cloned as SUCCEEDED
    with their latest checkpoints so downstream stages find their inputs.
    """
    from .pipeline.stages import stage_index

    existing = _active_run(version)
    if existing is not None:
        return existing
    if from_stage is not None and from_stage not in STAGES:
        raise ValueError(f'unknown stage {from_stage!r}')

    last = (VvlProcessingRun.objects.filter(version=version)
            .order_by('-id').first())
    attempt = (last.id + 1) if last else 1

    with transaction.atomic():
        run = VvlProcessingRun.objects.create(
            version=version,
            pipeline_version=PIPELINE_VERSION,
            idempotency_key=f'proc:{version.pk}:{attempt}',
            status=VvlProcessingRun.Status.PENDING,
        )
        resume_idx = stage_index(from_stage) if from_stage else len(STAGES)
        for i, stage in enumerate(STAGES):
            sr = VvlProcessingStageRun.objects.create(run=run, stage=stage)
            if i < resume_idx:
                # Clone latest successful checkpoint from the most recent
                # prior run so resumed stages see their inputs.
                sr.status = VvlProcessingStageRun.Status.SUCCEEDED
                sr.finished_at = timezone.now()
                sr.save(update_fields=['status', 'finished_at'])
                prev = _latest_prior_stage_run(version, stage,
                                               exclude_run=run)
                if prev is not None:
                    for cp in prev.checkpoints.all():
                        VvlProcessingCheckpoint.objects.create(
                            stage_run=sr, cursor=cp.cursor,
                            artifact_refs=cp.artifact_refs,
                            payload_hash=cp.payload_hash,
                            payload=cp.payload)
        version.status = VvlDocumentVersion.Status.PROCESSING
        version.save(update_fields=['status'])
        doc = version.document
        doc.status = doc.LifecycleStatus.PROCESSING
        doc.save(update_fields=['status', 'updated_at'])

    first_pending = STAGES[resume_idx] if resume_idx < len(STAGES) \
        else STAGES[-1]
    try:
        _enqueue(run.pk, first_pending)
    except Exception:  # noqa: BLE001
        logger.exception('vvl retry enqueue failed run=%s stage=%s',
                         run.pk, first_pending)
    logger.info('vvl processing retry run=%s version=%s from=%s',
                run.pk, version.pk, from_stage or 'start')
    return run


def _latest_prior_stage_run(version, stage, *, exclude_run=None):
    qs = (VvlProcessingStageRun.objects
          .filter(run__version=version, stage=stage,
                  status=VvlProcessingStageRun.Status.SUCCEEDED)
          .select_related('run'))
    if exclude_run is not None:
        # The new run's own cloned stage rows are already SUCCEEDED —
        # never clone checkpoints from ourselves.
        qs = qs.exclude(run=exclude_run)
    return qs.order_by('-run_id', '-id').first()


def processing_status(version: VvlDocumentVersion) -> dict:
    """Latest run + per-stage status for API/ops surfaces."""
    run = (VvlProcessingRun.objects
           .filter(version=version).order_by('-id').first())
    if run is None:
        return {'run': None, 'stages': {}}
    stages = {sr.stage: {
        'status': sr.status,
        'attempt_count': sr.attempt_count,
        'adapter': sr.adapter,
        'error': sr.error[:500] if sr.error else '',
        'started_at': sr.started_at.isoformat() if sr.started_at else None,
        'finished_at': (sr.finished_at.isoformat()
                        if sr.finished_at else None),
    } for sr in run.stage_runs.order_by('id')}
    return {
        'run': {
            'id': run.pk,
            'pipeline_version': run.pipeline_version,
            'idempotency_key': run.idempotency_key,
            'status': run.status,
            'error': run.error[:500] if run.error else '',
            'created_at': run.created_at.isoformat(),
            'finished_at': (run.finished_at.isoformat()
                            if run.finished_at else None),
        },
        'stages': stages,
    }
