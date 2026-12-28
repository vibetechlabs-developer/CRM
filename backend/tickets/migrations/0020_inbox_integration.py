from django.db import migrations, models
import django.db.models.deletion


def populate(apps, schema_editor):
    Ticket = apps.get_model("tickets", "Ticket")
    tickets = Ticket.objects.using(schema_editor.connection.alias)
    batch = []
    for ticket in tickets.only("pk", "ticket_type", "additional_notes").iterator(chunk_size=2000):
        notes = ticket.additional_notes or ""
        reason = {"NEW": "new_insurance", "RENEWAL": "renewal", "CHANGES": "address_change"}.get(ticket.ticket_type, "")
        if "[Form: Urgent Request]" in notes:
            reason = "urgent_request"
        elif "[Form: Customer Issue]" in notes:
            reason = "customer_issue"
        ticket.request_reason = reason
        batch.append(ticket)
        if len(batch) == 500:
            tickets.bulk_update(batch, ["request_reason"], batch_size=500)
            batch.clear()
    if batch:
        tickets.bulk_update(batch, ["request_reason"], batch_size=500)


class Migration(migrations.Migration):
    dependencies = [("tickets", "0019_create_ticket_no_seq"), ("clients", "0005_client_phone_last10")]
    operations = [
        migrations.AddField(model_name="ticket", name="request_reason",
            field=models.CharField(max_length=32, blank=True, default="", db_index=True)),
        migrations.AddField(model_name="ticket", name="public_form", field=models.BooleanField(default=False)),
        migrations.AddField(model_name="ticket", name="form_reference", field=models.CharField(max_length=255, blank=True, null=True)),
        migrations.AddField(model_name="ticket", name="form_phone", field=models.CharField(max_length=12, blank=True, default="")),
        migrations.CreateModel(name="InboxEvent", fields=[
            ("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
            ("event", models.CharField(max_length=32)),
            ("body", models.TextField()),
            ("attempts", models.PositiveSmallIntegerField(default=0)),
            ("created_at", models.DateTimeField(auto_now_add=True)),
            ("next_attempt_at", models.DateTimeField(db_index=True)),
            ("delivered_at", models.DateTimeField(blank=True, null=True)),
            ("failed_at", models.DateTimeField(blank=True, null=True)),
            ("lease_until", models.DateTimeField(blank=True, null=True)),
            ("lease_token", models.CharField(max_length=32, blank=True, default="")),
            ("ticket", models.ForeignKey(to="tickets.ticket", related_name="inbox_events", on_delete=django.db.models.deletion.CASCADE)),
        ]),
        migrations.RunPython(populate, migrations.RunPython.noop),
    ]
