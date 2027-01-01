from django.db import migrations, models
import django.db.models.deletion


class Migration(migrations.Migration):
    dependencies = [
        ('vvl', '0005_alter_vvldocument_moderation_state'),
    ]

    operations = [
        migrations.CreateModel(
            name='VvlDocumentCatalogueMetadata',
            fields=[
                ('id', models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name='ID')),
                ('material_type', models.CharField(choices=[('book', 'Book'), ('textbook', 'Textbook'), ('past_paper', 'Past paper'), ('notes', 'Notes'), ('paper', 'Paper'), ('problem_set', 'Problem set'), ('syllabus', 'Syllabus'), ('reference', 'Reference'), ('slides', 'Slides'), ('assignment', 'Assignment'), ('exam', 'Exam'), ('cat', 'CAT'), ('other', 'Other'), ('unknown', 'Unknown')], db_index=True, default='unknown', max_length=32)),
                ('category', models.CharField(blank=True, db_index=True, default='', max_length=128)),
                ('author', models.CharField(blank=True, db_index=True, default='', max_length=512)),
                ('institution', models.CharField(blank=True, db_index=True, default='', max_length=256)),
                ('language', models.CharField(blank=True, db_index=True, default='', max_length=16)),
                ('search_text', models.TextField(blank=True, default='')),
                ('raw_material_type', models.CharField(blank=True, default='', max_length=64)),
                ('metadata_source', models.CharField(choices=[('declared', 'Declared'), ('verified_assertion', 'Verified assertion'), ('backfill', 'Backfill'), ('unknown', 'Unknown')], db_index=True, default='unknown', max_length=32)),
                ('normalization_version', models.CharField(default='catalogue-v1', max_length=32)),
                ('created_at', models.DateTimeField(auto_now_add=True)),
                ('updated_at', models.DateTimeField(auto_now=True)),
                ('document', models.OneToOneField(on_delete=django.db.models.deletion.CASCADE, related_name='catalogue_metadata', to='vvl.vvldocument')),
            ],
        ),
        migrations.CreateModel(
            name='VvlStructureManifest',
            fields=[
                ('id', models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name='ID')),
                ('manifest_version', models.CharField(default='structure-v1', max_length=32)),
                ('canonical_hash', models.CharField(blank=True, default='', max_length=71)),
                ('status', models.CharField(choices=[('reliable', 'Reliable'), ('partial', 'Partial'), ('needs_reprocess', 'Needs reprocess'), ('unverified', 'Unverified'), ('unavailable', 'Unavailable')], db_index=True, default='unavailable', max_length=24)),
                ('page_count', models.PositiveIntegerField(blank=True, null=True)),
                ('chapters', models.JSONField(blank=True, default=list)),
                ('diagnostics', models.JSONField(blank=True, default=dict)),
                ('is_current', models.BooleanField(db_index=True, default=True)),
                ('created_at', models.DateTimeField(auto_now_add=True)),
                ('updated_at', models.DateTimeField(auto_now=True)),
                ('version', models.ForeignKey(on_delete=django.db.models.deletion.CASCADE, related_name='structure_manifests', to='vvl.vvldocumentversion')),
            ],
        ),
        migrations.AddConstraint(
            model_name='vvlstructuremanifest',
            constraint=models.UniqueConstraint(fields=('version', 'manifest_version'), name='vvl_unique_version_manifest_version'),
        ),
        migrations.AddConstraint(
            model_name='vvlstructuremanifest',
            constraint=models.UniqueConstraint(condition=models.Q(('is_current', True)), fields=('version',), name='vvl_unique_current_manifest_per_version'),
        ),
        migrations.AddIndex(
            model_name='vvldocumentcataloguemetadata',
            index=models.Index(fields=['material_type', 'category'], name='vvl_cat_type_cat_idx'),
        ),
        migrations.AddIndex(
            model_name='vvlstructuremanifest',
            index=models.Index(fields=['version', 'is_current'], name='vvl_manifest_ver_current_idx'),
        ),
    ]
