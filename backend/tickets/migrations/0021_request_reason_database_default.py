from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [("tickets", "0020_inbox_integration")]

    operations = [
        migrations.AlterField(
            model_name="ticket",
            name="request_reason",
            field=models.CharField(max_length=32, blank=True, default="", db_default="", db_index=True),
        ),
    ]
