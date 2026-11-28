"""Vendor-guarded pgvector HNSW index for approved personal-memory facts.

The index is deliberately created outside the model state so SQLite and
PostgreSQL installations without a recent pgvector extension remain valid.
HNSW requires pgvector >= 0.5.0. The index is partial: only approved facts
with a stored vector are eligible for semantic retrieval.
"""

from django.db import migrations

INDEX_NAME = "spark_memory_embedding_hnsw"


def _pgvector_version(cursor):
    cursor.execute("SELECT extversion FROM pg_extension WHERE extname = 'vector'")
    row = cursor.fetchone()
    if not row or not row[0]:
        return None
    try:
        parts = str(row[0]).split(".")
        return int(parts[0]), int(parts[1])
    except (TypeError, ValueError):
        return None


def create_index(apps, schema_editor):
    connection = schema_editor.connection
    if connection.vendor != "postgresql":
        return
    with connection.cursor() as cursor:
        version = _pgvector_version(cursor)
        if version is None or version < (0, 5):
            return
        cursor.execute(
            f"CREATE INDEX CONCURRENTLY IF NOT EXISTS {INDEX_NAME} "
            "ON pwanimate_sparkpersonalmemory "
            "USING hnsw (embedding vector_cosine_ops) "
            "WHERE status = 'approved' AND embedding IS NOT NULL"
        )


def drop_index(apps, schema_editor):
    connection = schema_editor.connection
    if connection.vendor != "postgresql":
        return
    with connection.cursor() as cursor:
        cursor.execute(f"DROP INDEX CONCURRENTLY IF EXISTS {INDEX_NAME}")


class Migration(migrations.Migration):

    # CONCURRENTLY cannot run inside a transaction; this keeps the index build
    # from blocking writes on a live table.
    atomic = False

    dependencies = [
        ("pwanimate", "0041_spark_memory_embedding_lifecycle"),
    ]

    operations = [
        migrations.RunPython(create_index, drop_index),
    ]
