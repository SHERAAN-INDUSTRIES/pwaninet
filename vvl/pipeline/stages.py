"""Pipeline stage registry — ordered S0–S10 stage keys.

Stage keys are persisted in ``VvlProcessingStageRun.stage`` (max_length=32)
and are a code-level contract: renaming a key orphans in-flight runs, so
treat changes as pipeline-version bumps.
"""

PIPELINE_VERSION = 'vvl-pipeline/1.0'

STAGES = [
    'identify',      # S0  magic-byte MIME detection + routing decision
    'validate',      # S1  size/extension/MIME policy, corruption/encryption
    'ingest',        # S2  originals confirmed persisted; detected MIME recorded
    'preprocess',    # S3  PDF repair/normalize when required
    'extract',       # S4  adapter text+layout+reading-order extraction
    'ocr',           # S5  OCR for pages lacking a usable text layer
    'structure',     # S6  element stream: headings/sections/tables/lists
    'canonicalize',  # S7  IR → vvl-canonical/1.0 → store_canonical
    'metadata',      # S8  document metadata candidates
    'classify',      # S9  deterministic metadata assertions
    'finalize',      # S10 quality report + mark_ready / emit_failed
]

TERMINAL_STAGE = 'finalize'

# Stages whose failure is non-retryable by default (policy/validation/
# canonical-correctness failures). Everything else defaults to retryable.
NON_RETRYABLE_CODES = frozenset({
    'unsupported_format',
    'validation_failed',
    'encrypted_document',
    'corrupt_document',
    'canonical_invalid',
    'too_many_pages',
    'file_too_large',
    'no_extractable_content',
})


def next_stage(stage: str):
    """Return the stage following ``stage`` in STAGES, or None at the end."""
    try:
        idx = STAGES.index(stage)
    except ValueError:
        return None
    return STAGES[idx + 1] if idx + 1 < len(STAGES) else None


def stage_index(stage: str) -> int:
    return STAGES.index(stage)
