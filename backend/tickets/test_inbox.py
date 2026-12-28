from datetime import timedelta
import hashlib
import hmac
import importlib
import json
from itertools import count
from unittest.mock import patch
from types import SimpleNamespace

from django.apps import apps
from django.db import connection
from django.test import TestCase
from django.utils import timezone

from clients.models import Client
from tickets.inbox import deliver_due
from tickets.models import InboxEvent, Ticket


class InboxIntegrationTests(TestCase):
    def setUp(self):
        # The production ticket number sequence is PostgreSQL-specific.
        original_save = Ticket.save
        numbers = count(1)

        def save_with_test_number(ticket, *args, **kwargs):
            if not ticket.ticket_no:
                ticket.ticket_no = f"INS-{next(numbers):05d}"
            return original_save(ticket, *args, **kwargs)

        for mock in (
            patch.object(Ticket, "save", save_with_test_number),
            patch.object(Ticket, "_trigger_email_notifications"),
            patch("tickets.signals.auto_assign_ticket"),
            patch("tickets.signals._schedule_whatsapp_notification"),
        ):
            mock.start()
            self.addCleanup(mock.stop)

    def make_client(self, email):
        return Client.objects.create(first_name="Test", last_name="Customer",
                                     email=email, phone="(555) 123-4567")

    def lookup(self, reason, key="test-api-key", phone="+15551234567"):
        return self.client.get("/api/wa/open-request", {"phone": phone, "reason": reason},
                               HTTP_X_API_KEY=key)

    def test_lookup_auth_errors_and_reason_separation(self):
        first = self.make_client("first@example.test")
        second = self.make_client("second@example.test")
        Ticket.objects.create(client=first, ticket_type="NEW", request_reason="urgent_request")
        old = Ticket.objects.create(client=first, ticket_type="NEW", request_reason="new_insurance")
        newest = Ticket.objects.create(client=second, ticket_type="NEW", request_reason="new_insurance")
        Ticket.objects.filter(pk=old.pk).update(created_at=timezone.now() - timedelta(days=1))
        Ticket.objects.create(client=second, ticket_type="CHANGES", request_reason="customer_issue")
        self.assertEqual(self.lookup("new_insurance", key="").status_code, 401)
        self.assertEqual(self.lookup("new_insurance", key="wrong").status_code, 401)
        self.assertEqual(self.lookup("unknown").status_code, 400)
        self.assertEqual(self.lookup("renewal", phone="123").status_code, 400)
        self.assertEqual(self.lookup("address_change").json(), {"open": False})
        result = self.lookup("new_insurance").json()
        self.assertEqual(result["request_id"], newest.ticket_no)
        self.assertTrue(result["created_at"].endswith("Z"))
        newest.status = "COMPLETED"
        newest.save()
        self.assertEqual(self.lookup("new_insurance").json()["request_id"], old.ticket_no)
        old.status = "DISCARDED"
        old.save()
        self.assertEqual(self.lookup("new_insurance").json(), {"open": False})
        self.assertTrue(self.lookup("urgent_request").json()["open"])

    def test_public_forms_capture_reference_and_close(self):
        for path, reason in (("new-business", "new_insurance"), ("renewal", "renewal"),
                             ("changes", "address_change"), ("urgent", "urgent_request")):
            with self.subTest(path=path):
                response = self.client.post(f"/api/forms/{path}/", {
                    "first_name": "Test", "last_name": "Customer",
                    "email": f"{path}@example.test", "phone": "9999999999",
                    "wa_phone": "5551234567", "ref": "ref-123", "src": "wa",
                    "license_number": "A12345678901234", "vin_number": "1HGCM82633A123456",
                    "notes": "Please call back",
                }, content_type="application/json")
                self.assertEqual(response.status_code, 201, response.content)
                ticket = Ticket.objects.get(ticket_no=response.json()["ticket_no"])
                self.assertEqual(ticket.request_reason, reason)
                self.assertEqual(ticket.client.phone, "(555) 123-4567")
                self.assertTrue(ticket.public_form)
                created = json.loads(ticket.inbox_events.get(event="request.created").body)
                self.assertEqual(created["phone"], "+15551234567")
                self.assertEqual(created["ref"], "ref-123")
                ticket.status = "COMPLETED"
                ticket.save()
                ticket.save()
                self.assertEqual(ticket.inbox_events.filter(event="request.closed").count(), 1)

    def test_invalid_link_and_non_public_tickets(self):
        response = self.client.post("/api/forms/renewal/", {
            "first_name": "Test", "last_name": "Customer", "email": "a@example.test",
            "phone": "5551234567", "wa_phone": "invalid",
        }, content_type="application/json")
        self.assertEqual(response.status_code, 400)
        ticket = Ticket.objects.create(client=self.make_client("b@example.test"), ticket_type="NEW")
        self.assertFalse(ticket.inbox_events.exists())
        self.assertFalse(InboxEvent.objects.exists())

    def test_legacy_backfills(self):
        customer = self.make_client("legacy@example.test")
        ticket = Ticket.objects.create(client=customer, ticket_type="NEW",
            additional_notes="[Form: Urgent Request]")
        Client.objects.filter(pk=customer.pk).update(phone_last10="")
        Ticket.objects.filter(pk=ticket.pk).update(request_reason="")
        editor = SimpleNamespace(connection=connection)
        for migration in ("clients.migrations.0005_client_phone_last10",
                          "tickets.migrations.0020_inbox_integration"):
            importlib.import_module(migration).populate(apps, editor)
        customer.refresh_from_db()
        ticket.refresh_from_db()
        self.assertEqual(customer.phone_last10, "5551234567")
        self.assertEqual(ticket.request_reason, "urgent_request")

    @patch("tickets.inbox.requests.post")
    def test_signed_delivery_and_retry(self, post):
        ticket = Ticket.objects.create(client=self.make_client("c@example.test"), ticket_type="RENEWAL",
            request_reason="renewal", public_form=True, form_phone="+15551234567", form_reference="abc")
        event = ticket.inbox_events.get()
        post.return_value.status_code = 503
        self.assertEqual(deliver_due(), 0)
        event.refresh_from_db()
        self.assertEqual(event.attempts, 1)
        self.assertGreater(event.next_attempt_at, timezone.now())
        body = post.call_args.kwargs["data"]
        signature = hmac.new(b"test-webhook-secret", body, hashlib.sha256).hexdigest()
        self.assertEqual(post.call_args.kwargs["headers"]["X-Signature"], signature)
        InboxEvent.objects.filter(pk=event.pk).update(next_attempt_at=timezone.now())
        post.return_value.status_code = 200
        self.assertEqual(deliver_due(), 1)
        event.refresh_from_db()
        self.assertIsNotNone(event.delivered_at)

    @patch("tickets.inbox.requests.post")
    def test_retry_exhaustion_and_event_order(self, post):
        ticket = Ticket.objects.create(client=self.make_client("retry@example.test"),
            ticket_type="NEW", request_reason="new_insurance", public_form=True,
            form_phone="+15551234567")
        ticket.status = "DISCARDED"
        ticket.save()
        created = ticket.inbox_events.get(event="request.created")
        closed = ticket.inbox_events.get(event="request.closed")
        post.return_value.status_code = 503
        for _ in range(6):
            InboxEvent.objects.filter(pk=created.pk).update(next_attempt_at=timezone.now())
            deliver_due(limit=1)
        created.refresh_from_db()
        closed.refresh_from_db()
        self.assertEqual(created.attempts, 6)
        self.assertIsNotNone(created.failed_at)
        self.assertEqual(closed.attempts, 0)
