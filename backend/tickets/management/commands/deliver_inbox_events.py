from django.core.management.base import BaseCommand
from tickets.inbox import deliver_due


class Command(BaseCommand):
    help = "Deliver due WhatsApp inbox events and retry failed deliveries."

    def add_arguments(self, parser):
        parser.add_argument("--limit", type=int, default=100)

    def handle(self, *args, **options):
        self.stdout.write(f"Delivered {deliver_due(max(1, options['limit']))} inbox events")
