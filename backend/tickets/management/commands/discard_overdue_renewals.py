from django.core.management.base import BaseCommand
from django.utils import timezone

from tickets.models import Ticket


class Command(BaseCommand):
    help = "Discard overdue renewal tickets whose renewal_date is in the past."

    def handle(self, *args, **options):
        today = timezone.localdate()
        now = timezone.now()
        overdue = Ticket.objects.filter(
            ticket_type="RENEWAL", renewal_date__lt=today,
        ).exclude(status="DISCARDED")
        # Public tickets must pass through save() to enqueue the close event.
        updated = overdue.filter(public_form=False).update(status="DISCARDED", discarded_at=now)
        for ticket in overdue.filter(public_form=True).iterator():
            ticket.status = "DISCARDED"
            ticket.save(update_fields=["status", "discarded_at"])
            updated += 1
        self.stdout.write(
            self.style.SUCCESS(
                f"Discarded {updated} overdue renewal ticket(s)."
            )
        )
