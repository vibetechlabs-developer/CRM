from django.db import migrations, models
import re


def populate(apps, schema_editor):
    Client = apps.get_model("clients", "Client")
    clients = Client.objects.using(schema_editor.connection.alias)
    batch = []
    for client in clients.only("pk", "phone").iterator(chunk_size=2000):
        digits = re.sub(r"[^0-9]", "", client.phone or "")
        client.phone_last10 = digits[-10:] if len(digits) >= 10 else ""
        batch.append(client)
        if len(batch) == 500:
            clients.bulk_update(batch, ["phone_last10"], batch_size=500)
            batch.clear()
    if batch:
        clients.bulk_update(batch, ["phone_last10"], batch_size=500)


class Migration(migrations.Migration):
    dependencies = [("clients", "0004_syntheticrunregistry")]
    operations = [
        migrations.AddField(model_name="client", name="phone_last10",
            field=models.CharField(max_length=10, blank=True, default="", db_index=True, editable=False)),
        migrations.RunPython(populate, migrations.RunPython.noop),
    ]
