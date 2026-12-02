import django.db.models.deletion
from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [("training", "0001_initial")]

    operations = [
        migrations.AddField(
            model_name="platformaccount",
            name="encrypted_session",
            field=models.TextField(blank=True, default="", editable=False),
        ),
        migrations.AddField(
            model_name="problem",
            name="canonical",
            field=models.ForeignKey(
                blank=True, null=True, on_delete=django.db.models.deletion.PROTECT,
                related_name="aliases", to="training.problem",
            ),
        ),
    ]
