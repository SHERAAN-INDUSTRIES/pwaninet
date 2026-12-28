# VVL Phase 2 — Implementation Report

**Status:** Implemented and tested (backend pipeline).
**Base:** `main` @ `eae4a67` + uncommitted working-tree changes (listed below).
**Date:** 2026-12-28.

## Test evidence (executed, not claimed)

| Command | Result |
|---|---|
| `venv/bin/python manage.py test vvl.tests.test_pipeline --noinput` | **27 tests, OK** (42.5 s) |
| `venv/bin/python manage.py test vvl --noinput` | **115 tests, OK** (226.9 s) — zero Phase-1 regressions |
| `venv/bin/python manage.py check` | 0 issues |
| `venv/bin/python manage.py migrate vvl` | `vvl.0003_vvlmetadataassertion` applied |

Environment: Python 3.14 venv, PyMuPDF 2.0, python-docx 1.2.0,
python-pptx 1.0.2, openpyxl 3.1.5, pillow 13, rapidocr-onnxruntime 1.2.3
(onnxruntime CPU), python-magic 0.4.27 + libmagic. No tesseract CLI /
traineddata on host — OCR provider is RapidOCR (verified: detects
"HELLO 42" @ 0.83 conf in ~5 s cold).

## Work packages

| WP | Scope | Status |
|---|---|---|
| A | Research + Phase-1 audit + architecture | Done — `VVL-PHASE-2-RESEARCH-REPORT.md`, `VVL-PHASE-2-ARCHITECTURE.md` |
| B | Intake validation, detection, routing | Done — `vvl/pipeline/detect.py` |
| C | Extraction adapters + IR | Done — `vvl/pipeline/adapters/*`, `ir.py` |
| D | OCR | Done — `adapters/ocr.py` (RapidOCR default, tesseract gated) |
| E | Normalization + canonicalization | Done — `structure.py`, `canonicalize.py` → `vvl-canonical/1.0` |
| F | Metadata + classification | Done — `metadata.py`, `classify.py`, `VvlMetadataAssertion` |
| G | Celery orchestration | Done — `vvl/tasks.py`, `vvl/processing.py`, checkpoints/retries/sweep |
| H | Storage, security, Spark handoff | Done — artifact storage + checksums, resource limits, `document.version.ready` + `VvlSparkIngestionState` |
| I | Tests, fixtures, docs, requirements | Done — `vvl/tests/test_pipeline.py`, `pipeline_fixtures.py`, `docs/vvl/*`, `requirements.txt` |

## Files

**New:** `vvl/pipeline/{__init__,detect,ir,structure,canonicalize,
metadata,classify,runner,stages,processing?}.py`,
`vvl/pipeline/adapters/{__init__,base,pdf,office,text,image,ocr}.py`,
`vvl/processing.py`, `vvl/migrations/0003_vvlmetadataassertion.py`,
`vvl/tests/{pipeline_fixtures,test_pipeline}.py`,
`docs/vvl/{RESEARCH,ARCHITECTURE,ADAPTERS,OPERATIONS,IMPLEMENTATION}`.

**Modified:** `vvl/models.py` (+`VvlMetadataAssertion`), `vvl/tasks.py`
(real `run_stage` + `sweep_stuck_runs`), `vvl/storage.py` (empty
`VVL_STORAGE_ROOT` fallback fix), `pwaninet/settings/base.py` (VVL limits
+ sweep beat), `requirements.txt` (pipeline deps).

## Spec coverage → tests

PDF text ✓, DOCX ✓, PPTX ✓, XLSX ✓, TXT/HTML/CSV ✓, image OCR ✓, scanned
PDF OCR ✓, unsupported formats ✓, corrupt docs ✓, MIME spoofing
(extension/content mismatch → warning, content wins) ✓, duplicates
(separate identities, same hash) ✓, idempotent stages/processing ✓,
retryable→terminal bounds ✓, resume-from-checkpoint ✓, storage failure
→ retryable ✓, outbox events ✓, Spark handoff state ✓, metadata
assertions unverified ✓, artifact checksums ✓.

## Notable fixes during verification

1. **Checkpoint shadowing:** `execute_stage` appends a trailing
   `{'summary':…}` checkpoint; `_stage_payload` now scans newest→oldest
   for the requested key instead of trusting the latest row.
2. **Retry clone self-reference:** `retry_processing` cloned checkpoints
   from the new run's own just-created SUCCEEDED stage rows → resumed
   stages saw empty inputs. `_latest_prior_stage_run` now excludes the
   current run.
3. **Storage root leak (pre-existing Phase-1 bug):** `VVL_STORAGE_ROOT=''`
   made `LocalVvlStorage` root `Path('')` → repo cwd; test/dev runs were
   writing `vvl/<doc>/<ver>/…` into the repo tree (59 tracked artifact
   files exist in git history from this). Fixed: empty root now falls
   back to `MEDIA_ROOT/vvl-private`. Historical tracked artifacts left
   untouched — flag for a separate cleanup decision.
4. **PyMuPDF 2.0 API:** repair uses `doc.save(garbage=4, deflate=True)`;
   `open()` takes no repair flags.
5. **PPTX adapter:** slide dimensions live on `Presentation`, not
   `Slide`.

## Deferred / honest gaps

- **Marker/Docling/Unstructured/Tika/Haystack:** evaluated in research
  report; not adopted (dependency weight vs. benefit on this host).
  PyMuPDF-direct is the working floor adapter; Docling remains an
  optional fallback behind the adapter interface.
- **Tesseract OCR:** provider implemented but auto-disabled (no CLI /
  traineddata / pytesseract on host). RapidOCR covers OCR needs.
- **Streaming intake:** `validate_upload`/`create_version` buffer files
  in memory (Phase-1 model retained); chunked streaming ingest deferred.
- **Artifact access API:** artifacts are stored + checksum'd; authorized
  download endpoint deferred to Phase 3.
- **Institutional taxonomy:** `VvlMetadataAssertion` schema ready;
  taxonomy binding deferred to Phase 5 per spec.
- **Auto-trigger:** nothing calls `start_processing` automatically yet —
  upload paths must invoke it (API wiring is a Phase-3 concern); the
  service entry point is `vvl.processing.start_processing(version)`.
- **Mixed native+OCR pages:** pages with a small native text layer AND
  OCR need keep both block sets (honest duplication, flagged via
  `page_outcome`).

## Operational notes

See `docs/vvl/VVL-PHASE-2-OPERATIONS.md` — env vars, beat schedule,
retry semantics, worker requirements (Celery worker on `vvl_queue`,
Postgres, Redis). Worker was not run during testing; stages were
executed synchronously through `runner.execute_stage` and the Celery
task body was exercised via `apply()`.
