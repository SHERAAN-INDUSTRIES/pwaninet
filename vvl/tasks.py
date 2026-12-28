"""Celery tasks — outbox drain, ingestion reconcile, processing pipeline.

Queue: ``vvl_queue`` (routed via ``CELERY_TASK_ROUTES['vvl.tasks.*']``).
Phase-2 implements the real stage dispatcher: one task per pipeline
stage, idempotent on ``(run_id, stage)``, with bounded retries and a
stuck-run sweeper for worker-death recovery.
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


@shared_task(name='vvl.tasks.run_stage', bind=True, acks_late=True,
             reject_on_worker_lost=True)
def run_stage(self, run_id: int, stage: str):
    """Execute one pipeline stage, then enqueue the next.

    Idempotent: the runner no-ops on already-succeeded stages, so Celery
    redelivery (acks_late) and manual re-enqueue are safe. Retryable
    stage errors use bounded exponential backoff; terminal errors are
    already persisted by the runner (run FAILED + failed event).
    """
    from django.conf import settings
    from .pipeline import runner
    from .pipeline.stages import next_stage

    try:
        result = runner.execute_stage(run_id, stage)
    except runner.RetryableStageError as exc:
        # Bounded backoff; the runner already capped attempts — when the
        # cap is hit it raises plain StageError instead, so reaching here
        # always means another attempt is allowed.
        base = int(getattr(settings, 'VVL_STAGE_RETRY_BASE_SECONDS', 5))
        countdown = base * (2 ** max(0, self.request.retries))
        raise self.retry(exc=exc, countdown=countdown)
    except runner.StageError:
        # Terminal failure already recorded by the runner.
        logger.warning('vvl stage terminal failure run=%s stage=%s',
                       run_id, stage)
        return {'run_id': run_id, 'stage': stage, 'status': 'failed'}

    nxt = result.get('next_stage')
    done = result.get('status') in ('succeeded', 'skipped') \
        or result.get('idempotent')
    if nxt and done:
        run_stage.delay(run_id, nxt)
    return result


@shared_task(name='vvl.tasks.sweep_stuck_runs', bind=True, max_retries=1)
def sweep_stuck_runs(self):
    """Beat task: re-enqueue stage runs stuck RUNNING past the Celery hard
    limit (worker death / lost task)."""
    from .pipeline import runner
    try:
        return runner.sweep_stuck_runs()
    except Exception as exc:  # noqa: BLE001
        logger.exception('vvl stuck-run sweep failed')
        raise self.retry(exc=exc, countdown=60)
