# VVL — Celery Worker Failure Forensic Report

**Date:** 2026-12-28 · **Host:** zayne-HP-ProBook-640-G2 (hosted dev) · **Mode:** READ-ONLY

## 1. Executive verdict

The dev Celery worker (`pwaninet-dev@zayne-HP-ProBook-640-G2`) died
abruptly at approximately **22:44:20 EAT on 2026-12-28**, during a
system-wide **disk-exhaustion event** (filesystem hit 0 bytes free at
~22:40:31) coinciding with a Docker image build and the VVL test suite
on a memory-constrained 7.1 GiB host.

**Termination class: SIGKILL-class (ungraceful).** The worker log ends
mid-line with no shutdown sequence — unlike the documented graceful
restart pattern (Nov 26: `WorkerShutdown` / `WorkerLostError: signal 15`
traceback). No Python exception, broker error, or application fault
preceded the death.

**Root cause: NOT fully provable from surviving evidence.** The two
resource-exhaustion mechanisms (kernel OOM-kill, ENOSPC-induced crash)
cannot be distinguished because the logging infrastructure itself was
failing at the time (rsyslog ENOSPC storm; journald suppressed 400k+
messages). Ranked hypotheses in §5.

## 2. Worker startup mechanism — VERIFIED

- Started ~**17:22:42 EAT** (worker.log line 79046:
  `pwaninet-dev@zayne-HP-ProBook-640-G2 ready.`), matching the
  `hosted:release`/`dev-services.py restart` window (uvicorn:8010 and
  beat pid 43612 also started 17:21–17:22).
- Command (per `scripts/dev-services.py:143-147`):
  `celery -A pwaninet worker --detach --loglevel=info --concurrency=2
   --hostname pwaninet-dev@zayne-HP-ProBook-640-G2
   --queues default,media_queue,docs_queue,search_queue,vvl_queue
   --pidfile .dev-services/worker.pid --logfile .dev-services/worker.log`
- Process manager: **none** — bare detached process, no systemd unit,
  no supervisor, no Docker. Beat survives independently (still running,
  pid 43612).
- Anomaly: `.dev-services/worker.pid` **does not exist** — either the
  start path differed or the pidfile was removed; the running worker's
  PID is unrecoverable.

## 3. Timeline

| Time (EAT) | Event | Evidence |
|---|---|---|
| 17:21–17:22 | hosted release restarts Django adapter + worker + beat | process start times, uvicorn-8010.log, beat.pid mtime |
| 21:09–22:53 | Phase-2 commits land; full `manage.py test vvl` runs (~279 s, OCR-heavy) | git log, test output |
| ~21:55–22:52 | Docker image build active (apt 900 MB install, pip, playwright downloads; buildkit mount/veth churn in kernel log) | syslog dockerd/buildkit entries |
| 22:26–22:36 | `manage.py test vvl` completes 120/120 (heavy RAM: RapidOCR/ONNX in test DB) | test runner output |
| **22:40:31** | **Disk reaches 0 bytes** — rsyslog begins ENOSPC write-error storm | syslog: `rsyslogd ... No space left on device` |
| 22:40:40 | Last worker log *record* timestamp (drain_outbox tick) | worker.log |
| **~22:44:20** | worker.log mtime; file ends **mid-line** inside a log record | `stat`, `xxd` tail |
| 22:43–23:0x | journald suppresses 400k+ rsyslog messages; hermes/sqlite also hit ENOSPC | journald "Suppressed N messages", hermes tracebacks |
| ~23:05 | Android caches deleted → ~18 GB freed (operator action) | session record |

## 4. Evidence

**Abrupt termination (SIGKILL-class):**
- `worker.log` final bytes end mid-token: `...drain_outbox[4a324e` —
  no newline, no `Warm shutdown`, no `WorkerLostError` (the graceful
  pattern documented in `worker.log.1` for the Nov 26 SIGTERM restart).
- File size 13,414,400 bytes, mtime `2026-12-28 22:44:20` — later than
  the last record timestamp, consistent with buffered writes flushed
  until the process died mid-write.

**System-wide resource exhaustion at the same window:**
- rsyslog ENOSPC storm begins **22:40:31** (`/var/log/syslog`), ~9 s
  after the last worker record and ~4 min before log mtime.
- journald: `Suppressed 403007 messages from rsyslog.service` (22:43),
  `Forwarding to syslog missed 205183 messages` — logging degraded.
- Concurrent load: docker buildkit container churn (kernel log
  22:39–22:52), pytest suite, uvicorn, nginx, postgres/redis/spark
  containers, desktop session — on **7.1 GiB RAM** (currently still
  ~1.6 GiB available, 3.1 GiB swap in use).

**Negative evidence (what was NOT found):**
- No kernel OOM-kill record: `journalctl -k` 22:35–22:45 window and
  `/var/log/kern.log` contain no `oom`/`Out of memory`/`Killed process`
  entries (kernel logging itself functioned — docker veth messages
  present through 22:52).
- `systemd-oomd`: no journal entries since boot.
- No core dump for python/celery in `/var/crash` or `coredumpctl`.
- No application error in worker.log tail — last 500 lines are routine
  successful `drain_outbox` ticks.
- No manual `kill`/`dev-services stop` in `~/.bash_history`.
- Beat (pid 43612) survived — rules out host crash/power loss.

## 5. Root-cause assessment

**Confirmed:** ungraceful SIGKILL-class termination ~22:44:20 during a
disk-full + memory-pressure window driven by a concurrent Docker build
and test suite. Not an application bug; not a broker/DB failure; not a
graceful stop.

**Ranked hypotheses:**

1. **Resource-exhaustion kill (most likely, mechanism unproven).**
   Kernel OOM-killer is the usual SIGKILL source, but no OOM record
   survives — journald was degraded and rsyslog was in an ENOSPC loop,
   so a kill record could have been lost. Alternatively the process
   died from an unhandled ENOSPC path (Celery/billiard internals) —
   Python logging failures alone don't kill a process, but billiard's
   semaphore/temp-file or result-backend writes failing could.
2. **Native-code crash (SIGSEGV/SIGABRT).** A hard crash in a C
   extension produces exactly this signature (truncated log, no
   traceback). MainProcess touches little native code, but psycopg2/
   redis client calls were in flight. No core dump survives to confirm
   or exclude.
3. **Manual/external kill.** No evidence in shell history or service
   logs; cannot be fully excluded.

**What is missing:** the kernel's own kill record (if any) may have
been lost to the journald/rsyslog ENOSPC storm; no exit status or
signal is recoverable for a detached process; sysstat has no `sa28`
file for today so no per-process memory timeline exists.

## 6. Recommended corrective action (NOT implemented)

1. Restart the worker via the supported path:
   `cd /home/zayne/projects/pwaninet && venv/bin/python scripts/dev-services.py`
   (it probes `inspect ping`, starts detached with pidfile/logfile,
   subscribes `vvl_queue`). Then restart beat the same way so
   `vvl-sweep-stuck-runs` registers.
2. Before restarting, confirm disk headroom (`df -h /` — currently
   ~14 GB free) and memory (`free -h`).
3. Consider `--max-memory-per-child` or reduced `--concurrency` for the
   dev worker on this 7.1 GiB host if heavy VVL OCR tasks are expected.

## 7. Safe recovery prerequisites

- Disk: ≥5 GB free before restarting (currently OK post-cleanup).
- Queues: `vvl_queue` holds ~285 mostly-idempotent `drain_outbox` ticks
  plus `default` 82 / `docs_queue` 26 — worker restart will drain them;
  no purge needed (do NOT purge — tasks are legitimate).
- Beat: restart required regardless (stale schedule missing
  `vvl-sweep-stuck-runs` — separate finding in the hosted-dev audit).
- Code freshness: worker/beat will load current working tree incl.
  Phase-2 commits — desired.
- Optional hardening for the future: run dev-services under a
  process supervisor or systemd --user unit so crashes auto-restart
  and exits are recorded; keep ≥10% disk headroom during image builds.

---

## 8. Recovery and live verification (2026-12-28 ~23:31 EAT)

Worker recovered using the canonical hosted-dev command (same as
`hosted:release` uses for Celery):

```
cd /home/zayne/projects/pwaninet
DJANGO_SETTINGS_MODULE=pwaninet.settings.hosted_dev PYTHONUNBUFFERED=1 \
  venv/bin/python scripts/dev-services.py start \
  --root /home/zayne/projects/pwaninet --app pwaninet \
  --settings pwaninet.settings.hosted_dev --only worker
```

`--only worker` scoped the action so Beat (pid 43612) was probed-and-
reused, not restarted. Output: `Celery worker is ready (Beat skipped
via --only worker)`.

**Startup evidence:**
- PID **487330**, alive, RSS ~190 MB at start; cmdline matches the
  managed template incl. `--queues default,media_queue,docs_queue,
  search_queue,vvl_queue` and `.dev-services/worker.pid` now exists.
- worker.log shows `pwaninet-dev@zayne-HP-ProBook-640-G2 ready.` and
  immediate consumption of the backlog — no import/config errors.

**Queue drain (observed, not assumed):**

| Queue | Before | ~15 s after start | Final |
|---|---|---|---|
| vvl_queue | 535 | 456 | 0 |
| default | 155 | 69 | drained |
| docs_queue | 48 | 0 | 0 |

All sampled tasks succeeded (`drain_outbox`, `reconcile_calls`,
`reconcile_presence_offline`, `recover_agent_runs`, `recover_memory_
dispatch`) — legitimate backlog, no failures/retries observed.

**VVL end-to-end smoke test (real execution, not queue-entry):**

1. Created `VvlDocument` id=1 + version id=1 via
   `services.create_version` with a generated 1-page PDF
   (`vvl-smoke.pdf`) under `settings.hosted_dev` — the same settings
   the worker runs.
2. `transaction.on_commit` auto-trigger fired `start_processing`;
   `VvlProcessingRun` id=1 created, 11 stage rows.
3. Worker executed all stages via `vvl.tasks.run_stage` (worker.log:
   `vvl stage ok run=1 stage=…` for identify→validate→ingest→
   preprocess→extract→ocr→structure→canonicalize→metadata→classify→
   finalize). ocr/preprocess `skipped` (searchable PDF, no repair
   needed); all others `succeeded`.
4. Run status `succeeded` in ~35 s; `VvlDocumentVersion.status=ready`.
5. **Artifacts on disk** under hosted-dev MEDIA_ROOT
   (`.cache/hosted-dev/media/vvl-private/`): `original/0-vvl-smoke.pdf`
   + `artifact/{extract-0,ir,structure,canonical,metadata}.json`;
   5 `VvlDerivedArtifact` rows.
6. **Outbox→stream:** beat's `drain_outbox` published
   `document.version.ready`; `XLEN vvl:events:content = 1` with a
   valid `vvl-events/1.0` envelope (`doc:vvl.1`/`docver:vvl.1`,
   `canonical_document_hash` present, `processing_version
   vvl-pipeline/1.0`).
7. `VvlSparkIngestionState` row created `ack_status=announced`
   (announcement-only; no consumer exists — expected).

**Post-recovery resources:** worker RSS ~190 MB; host RAM still tight
(~1.2–1.7 GiB available), disk 14 GB free. Beat unchanged.

**Remaining blockers:** none for VVL pipeline operation in dev.
Spark acknowledgement remains blocked on the unimplemented SW-4
consumer; `dev.pwaninet.app` (:8000) still down (separate issue);
uvicorn:8010 predates Phase-2 commits (restart only if the adapter
itself must serve new VVL code paths — the worker already runs current
code).
