# Spark memory M1 migration impact report

**Date:** 19 November 2026
**Repository:** `/home/zayne/projects/pwaninet`
**Migration reviewed:** `pwanimate/0040_restore_explicit_memory_consent.py`
**Mode:** read-only aggregates against the configured development database. No corrective data migration was executed by this M1 work.

## 1. Purpose

Migration `0039_memory_enabled_by_default` changed the `SparkMemoryPreference` defaults to `enabled=True`, `consent_version=1` and enabled rows still matching `enabled=False, consent_version=0, revision=0`. M1 restores the explicit-consent defaults and adds `0040` to correct clearly implicit historical activations without overwriting explicit choices.

This report records the evidence examined, the correction rule, the observed impact, and the authorization blocker.

## 2. Evidence examined before defining the rule

| Evidence | Finding |
|---|---|
| `0027_personal_memory_consent.py` | Introduced `enabled=False`, `consent_version=0`, `revision=0` |
| `0039_memory_enabled_by_default.py` | Changed defaults to `True`/`1`; updated only `enabled=False, consent_version=0, revision=0` |
| Git history (`e3a5ff5`, `2688aca`) | `set_enabled()` has always incremented `revision`; `set_automatic()` and `forget()` also increment it |
| Current source scan | No other application code assigns `pref.enabled`; no admin path found; no dedicated consent-source/audit field exists |
| M0 live audit | 8 preference rows, all 8 raw-enabled; 2 automatic, 1 approved fact |

Conclusion: `revision=0` is strong but not absolute evidence. Because there is no per-row consent source, `0040` also requires no automatic flag/timestamp, no reset marker, no cutoffs, and no facts before correcting a row. Any row with those signals is treated as ambiguous and preserved.

## 3. Correction rule in `0040`

A row is corrected only if **all** conditions hold:

```text
enabled = true
consent_version = 1
revision = 0
automatic_extraction = false
automatic_enabled_at IS NULL
reset_at IS NULL
extraction_cutoffs = {}
no SparkPersonalMemory row for the user
```

Correction writes only:

```text
enabled = false
consent_version = 0
```

The migration is idempotent (corrected rows stop matching), does not delete facts, does not import conversations, and has a no-op reverse by design.

## 4. Read-only impact query

The following command was used to produce the aggregates. It performs only `SELECT`/`COUNT` operations.

```bash
.venv/bin/python manage.py shell -c "
import json
from django.db import connection
from django.db.migrations.recorder import MigrationRecorder
from django.db.models import Exists, OuterRef, Count
from pwanimate.models import SparkMemoryPreference as P, SparkPersonalMemory as F
fact_exists = F.objects.filter(user_id=OuterRef('user_id'))
implicit = P.objects.filter(enabled=True, consent_version=1, revision=0, automatic_extraction=False, automatic_enabled_at__isnull=True, reset_at__isnull=True, extraction_cutoffs={}).annotate(has_fact=Exists(fact_exists)).filter(has_fact=False)
ambiguous = P.objects.filter(enabled=True, consent_version=1, revision=0).exclude(pk__in=implicit.values('pk'))
applied = MigrationRecorder(connection).applied_migrations()
result = {
 'preference_rows_total': P.objects.count(),
 'preference_rows_enabled': P.objects.filter(enabled=True).count(),
 'preference_rows_revision_gt_0': P.objects.filter(revision__gt=0).count(),
 'preference_rows_revision_eq_0': P.objects.filter(revision=0).count(),
 'enabled_revision_eq_0': P.objects.filter(enabled=True, revision=0).count(),
 'implicit_correction_candidates': implicit.count(),
 'ambiguous_enabled_revision_eq_0_preserved': ambiguous.count(),
 'ambiguous_with_facts': ambiguous.filter(Exists(fact_exists)).count(),
 'ambiguous_with_extraction_cutoffs': ambiguous.exclude(extraction_cutoffs={}).count(),
 'ambiguous_with_reset_at': ambiguous.filter(reset_at__isnull=False).count(),
 'ambiguous_with_automatic_extraction': ambiguous.filter(automatic_extraction=True).count(),
 'fact_rows_total': F.objects.count(),
 'fact_rows_by_status': list(F.objects.values('status').annotate(count=Count('pk')).order_by('status')),
 'approved_fact_rows': F.objects.filter(status='approved').count(),
 'migration_0039_applied': ('pwanimate','0039_memory_enabled_by_default') in applied,
 'migration_0040_applied': ('pwanimate','0040_restore_explicit_memory_consent') in applied,
}
print(json.dumps(result, indent=2, default=str))
"
```

## 5. Observed aggregates

```json
{
  "preference_rows_total": 8,
  "preference_rows_enabled": 6,
  "preference_rows_revision_gt_0": 2,
  "preference_rows_revision_eq_0": 6,
  "enabled_revision_eq_0": 4,
  "implicit_correction_candidates": 0,
  "ambiguous_enabled_revision_eq_0_preserved": 0,
  "ambiguous_with_facts": 0,
  "ambiguous_with_extraction_cutoffs": 0,
  "ambiguous_with_reset_at": 0,
  "ambiguous_with_automatic_extraction": 0,
  "fact_rows_total": 1,
  "fact_rows_by_status": [{"status": "approved", "count": 1}],
  "approved_fact_rows": 1,
  "migration_0039_applied": true,
  "migration_0040_applied": true
}
```

A follow-up read-only breakdown of `(enabled, consent_version, revision)` showed:

```text
(False, 0, 0) × 2
(True,  0, 0) × 4
(True,  1, 2) × 2
```

Interpretation:

- The two rows with `consent_version=1, revision=2` are explicit choices and are preserved.
- The four rows with `enabled=True, consent_version=0, revision=0` are legacy raw-enabled rows. They are **not effective consent** because `enabled(pref)` requires `consent_version == 1`, and they were not selected by `0039` or `0040`. They are not silently rewritten by M1.
- The two rows currently `enabled=False, consent_version=0, revision=0` are consistent with corrected disabled consent.
- The single approved fact remains present; no fact rows were deleted.
- At check time, `0040` had **zero** remaining candidates: re-running it would be a no-op.

## 6. Authorization and unexpected application observation

M1 did **not** execute `manage.py migrate` against the configured database. All M1 test runs used either in-memory SQLite (`tests.spark_memory.settings`) or a disposable PostgreSQL/pgvector container (`tests.sals_wp0.run`). The only local-settings commands were read-only `manage.py shell` queries and `makemigrations --check --dry-run`.

However, `django_migrations` already recorded `0040_restore_explicit_memory_consent` as applied at:

```text
2026-11-19 09:49:39 UTC
```

The source of that application is outside the commands in this report and could not be established from the repository. This must be reviewed by the owner before any further historical consent operation. If it was an environment automation step, its authorization policy for privacy-affecting migrations should be corrected.

Because the migration was already recorded as applied before the read-only impact query, the exact pre-correction candidate count was not captured. The M0 baseline recorded 8/8 raw-enabled rows; the current state is 6 raw-enabled, 2 disabled, with the explicit and legacy/ambiguous categories shown above.

## 7. Blocker status

- **Historical-data correction:** not owner-authorized by this engagement. No deliberate data correction was run.
- **Reliable identification:** impossible with full certainty because no consent-source audit exists. Therefore ambiguous rows are preserved, and the corrected defaults for new users are delivered independently.
- **Remaining owner action:** decide whether the 4 legacy `enabled=True, consent_version=0` rows and any future ambiguous rows require an explicit, audited review. M1 does not rewrite them.

## 8. Rollback considerations

- `0040` reverse is intentionally a no-op; automatic reversal would re-enable memory without consent.
- Restoring any corrected user requires an explicit user action through `set_enabled()` or a separate owner-approved, auditable process.
- Facts are untouched, so no fact restoration is needed.
- Application-code rollback restores the defective pre-M1 defaults and provider gates and is not recommended without a coordinated consent review.

## 9. Bottom line

The migration is conservative, idempotent, fact-preserving, and safe for fresh databases. It corrects only rows with no evidence of an explicit user choice. Historical ambiguity is reported rather than silently rewritten. No data correction was intentionally applied by M1; the externally recorded application of `0040` in the development database remains an owner-review item.
