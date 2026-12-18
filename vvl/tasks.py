"""Celery tasks — outbox drain + processing stage skeleton.

Queue: ``vvl_queue`` (added to CELERY_TASK_QUEUES/routes in settings).
Phase-1 wires only the outbox publisher; stage tasks are stubs that fail
honestly until the processing pipeline lands (Phase-3, post-bake-off).
"""

import logging

from celery import shared_task

logger = logging.getLogger(__name__)


@shared_task(name='vvl.tasks.drain_outbox', bind=True, max_retries=3)
def drain_outbox(self):
    """Beat task: publish pending outbox rows to Redis Streams."""
    from .outbox import drain_outbox as _drain
    try:
        return _drain()
    except Exception as exc:  # noqa: BLE001
        logger.exception('vvl outbox drain failed')
        raise self.retry(exc=exc, countdown=30)


@shared_task(name='vvl.tasks.reconcile_spark_ingestion', bind=True, max_retries=3)
def reconcile_spark_ingestion(self):
    """Beat task (~10 min): re-announce ingestion drift from durable state.

    Recovers events lost to stream trimming, Redis outages and worker
    failures — the safety net required by contract §5.4 / validation/05.
    """
    from .reconcile import reconcile_ingestion as _reconcile
    try:
        return _reconcile()
    except Exception as exc:  # noqa: BLE001
        logger.exception('vvl ingestion reconcile failed')
        raise self.retry(exc=exc, countdown=60)


@shared_task(name='vvl.tasks.emit_observability_snapshot')
def emit_observability_snapshot():
    """Beat task: log the VVL metrics snapshot (outbox depth, ingestion
    ack distribution, processing backlog)."""
    from . import observability
    return observability.emit_snapshot()


@shared_task(name='vvl.tasks.run_stage', bind=True, max_retries=3)
def run_stage(self, run_id: int, stage: str):
    """Stage-runner stub — Phase-3 implements real adapters.

    Fails the stage run honestly rather than silently succeeding.
    """
    from .models import VvlProcessingRun, VvlProcessingStageRun
    from django.utils import timezone

    stage_run = (VvlProcessingStageRun.objects
                 .select_related('run')
                 .get(run_id=run_id, stage=stage))
    stage_run.status = VvlProcessingStageRun.Status.FAILED
    stage_run.error = 'processing pipeline not implemented (Phase-3 gated on bake-off)'
    stage_run.finished_at = timezone.now()
    stage_run.save(update_fields=['status', 'error', 'finished_at'])
    run = stage_run.run
    run.status = VvlProcessingRun.Status.FAILED
    run.finished_at = timezone.now()
    run.error = stage_run.error
    run.save(update_fields=['status', 'finished_at', 'error'])
    return {'run_id': run_id, 'stage': stage, 'status': 'failed'}
