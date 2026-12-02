from django.db import migrations


class Migration(migrations.Migration):
    dependencies = [("training", "0010_account_rating_profile")]

    operations = [
        # PostgreSQL JSONB subtraction preserves the order of the remaining sources.
        migrations.RunSQL(
            """
            DELETE FROM training_record
            WHERE sources ?| ARRAY['manual', 'csv']
              AND sources - ARRAY['manual', 'csv'] = '[]'::jsonb;

            UPDATE training_record
            SET sources = sources - ARRAY['manual', 'csv']
            WHERE sources ?| ARRAY['manual', 'csv'];
            """,
            # Reversing the schema cannot reconstruct discarded submissions or tags.
            reverse_sql=migrations.RunSQL.noop,
        ),
        migrations.DeleteModel(name="ImportBatch"),
    ]
