# Generated for VPS-02: server-side audio segment trim metadata.

from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ('posts', '0040_comment_attachment_image_comment_attachment_meta_and_more'),
    ]

    operations = [
        migrations.AddField(
            model_name='post',
            name='audio_start',
            field=models.FloatField(blank=True, null=True, help_text='VPS-02: selected segment start (seconds) for published audio'),
        ),
        migrations.AddField(
            model_name='post',
            name='audio_end',
            field=models.FloatField(blank=True, null=True, help_text='VPS-02: selected segment end (seconds); null = to end'),
        ),
        migrations.AddField(
            model_name='post',
            name='audio_title',
            field=models.CharField(blank=True, max_length=200, null=True, help_text='VPS-02: display title for attached audio'),
        ),
    ]
