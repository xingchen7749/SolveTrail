from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [("training", "0002_platform_sync")]

    operations = [
        migrations.AddField(
            model_name="platformaccount", name="encrypted_api_credentials",
            field=models.TextField(blank=True, default="", editable=False),
        ),
        migrations.AddField(
            model_name="platformaccount", name="sync_watermarks",
            field=models.JSONField(blank=True, default=dict, editable=False),
        ),
        migrations.AddField(model_name="syncjob", name="full", field=models.BooleanField(default=False)),
        migrations.AddField(
            model_name="syncjob", name="started_at", field=models.DateTimeField(blank=True, null=True),
        ),
        migrations.AddField(
            model_name="syncjob", name="next_attempt_at", field=models.DateTimeField(blank=True, null=True),
        ),
        migrations.AddField(
            model_name="syncjob", name="attempt_id", field=models.UUIDField(editable=False, null=True),
        ),
        migrations.AddField(
            model_name="syncjob", name="source_state", field=models.JSONField(blank=True, default=dict, editable=False),
        ),
    ]
