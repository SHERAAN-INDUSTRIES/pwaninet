"""Restore explicit personal-memory consent.

Migration 0039 deliberately changed the defaults and enabled rows that still
looked like untouched pre-0027 defaults.  This corrective migration restores
the original explicit-consent contract for rows that can be identified as
implicitly activated.

The discriminator is deliberately narrow.  A row is only corrected when all of
the following hold:

* ``enabled=True`` and ``consent_version=1``;
* ``revision=0`` (``set_enabled``/``set_automatic``/``forget`` increment it);
* automatic extraction was never enabled;
* the user never reset/forget their memory or recorded an extraction cutoff;
* the user has no existing personal-memory rows.

Rows carrying any of those signals are ambiguous evidence of a user choice and
are preserved for explicit review.  Approved facts are never deleted, and no
conversation history is imported.  The operation is idempotent: a corrected
row no longer matches the selection on a subsequent run.

The reverse operation is intentionally a no-op.  Re-enabling memory would
require an explicit user choice, not a migration rollback.
"""
from django.db import migrations, models


def restore_explicit_consent(apps, schema_editor):
    SparkMemoryPreference = apps.get_model("pwanimate", "SparkMemoryPreference")
    SparkPersonalMemory = apps.get_model("pwanimate", "SparkPersonalMemory")

    implicit = SparkMemoryPreference.objects.filter(
        enabled=True,
        consent_version=1,
        revision=0,
        automatic_extraction=False,
        automatic_enabled_at__isnull=True,
        reset_at__isnull=True,
    ).order_by("pk")

    to_disable = []
    for pref in implicit.iterator():
        # Any explicit memory action makes the row ambiguous. Preserve it.
        if pref.extraction_cutoffs:
            continue
        if SparkPersonalMemory.objects.filter(user_id=pref.user_id).exists():
            continue
        to_disable.append(pref.pk)

    if to_disable:
        SparkMemoryPreference.objects.filter(pk__in=to_disable).update(
            enabled=False,
            consent_version=0,
        )


class Migration(migrations.Migration):

    dependencies = [
        ("pwanimate", "0039_memory_enabled_by_default"),
    ]

    operations = [
        migrations.AlterField(
            model_name="sparkmemorypreference",
            name="enabled",
            field=models.BooleanField(default=False),
        ),
        migrations.AlterField(
            model_name="sparkmemorypreference",
            name="consent_version",
            field=models.PositiveIntegerField(default=0),
        ),
        migrations.RunPython(
            restore_explicit_consent,
            migrations.RunPython.noop,
        ),
    ]
