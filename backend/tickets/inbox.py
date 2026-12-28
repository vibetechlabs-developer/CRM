import hashlib
import hmac
import json
import logging
import threading
from datetime import timedelta
from uuid import uuid4

import requests
from django.conf import settings
from django.db import connections, transaction
from django.http import JsonResponse
from django.utils import timezone
from django.views.decorators.http import require_GET

from common.wa_phone import link_phone, wa_phone
from .models import InboxEvent, Ticket

logger = logging.getLogger(__name__)
REASONS = {"new_insurance", "renewal", "address_change", "urgent_request"}
TERMINAL = {"COMPLETED", "DISCARDED"}
# Six attempts, with the final retry due 24 hours after the event.
RETRY_SECONDS = (0, 60, 300, 1800, 7200, 86400)


@require_GET
def open_request(request):
    key = settings.WA_INBOX_API_KEY
    supplied = request.headers.get("X-Api-Key", "")
    if not key or not hmac.compare_digest(key.encode(), supplied.encode()):
        return JsonResponse({"error": "Unauthorized"}, status=401)
    reason = request.GET.get("reason", "")
    digits = link_phone(request.GET.get("phone"))
    if reason not in REASONS or not digits:
        return JsonResponse({"error": "Invalid reason or phone"}, status=400)
    ticket = (Ticket.objects.filter(client__phone_last10=digits, request_reason=reason)
              .exclude(status__in=TERMINAL).order_by("-created_at", "-pk")
              .values("ticket_no", "status", "created_at").first())
    if not ticket:
        return JsonResponse({"open": False})
    return JsonResponse({"open": True, "request_id": str(ticket["ticket_no"]),
                         "status": ticket["status"], "created_at": utc_text(ticket["created_at"])})


def utc_text(value):
    from datetime import timezone as dt_timezone
    return value.astimezone(dt_timezone.utc).isoformat().replace("+00:00", "Z")


def enqueue_event(ticket, event):
    if not ticket.public_form or ticket.request_reason not in REASONS:
        return
    phone = ticket.form_phone or wa_phone(ticket.client.phone)
    if not phone:
        logger.warning("Cannot enqueue inbox event for ticket %s without a valid phone", ticket.ticket_no)
        return
    now = timezone.now()
    payload = {"event": event, "request_id": str(ticket.ticket_no), "phone": phone,
               "reason": ticket.request_reason, "status": ticket.status,
               "ref": ticket.form_reference, "at": utc_text(ticket.created_at if event == "request.created" else now)}
    InboxEvent.objects.create(ticket=ticket, event=event,
        body=json.dumps(payload, separators=(",", ":"), ensure_ascii=False), next_attempt_at=now)
    if settings.WA_WEBHOOK_URL and settings.WA_WEBHOOK_SECRET:
        def wake_worker():
            def run():
                try:
                    deliver_due()
                except Exception:
                    logger.exception("Inbox background delivery failed")
                finally:
                    connections.close_all()
            threading.Thread(target=run, daemon=True, name="inbox-delivery").start()
        transaction.on_commit(wake_worker)


def deliver_due(limit=100):
    """Claim events briefly, send outside the transaction, and persist retry state."""
    if not settings.WA_WEBHOOK_URL or not settings.WA_WEBHOOK_SECRET:
        return 0
    if not settings.WA_WEBHOOK_URL.startswith("https://"):
        raise ValueError("WA_WEBHOOK_URL must use HTTPS")
    delivered = 0
    for _ in range(limit):
        now = timezone.now()
        with transaction.atomic():
            candidates = (InboxEvent.objects.select_for_update(skip_locked=True)
                .filter(delivered_at__isnull=True, failed_at__isnull=True, next_attempt_at__lte=now)
                .filter(models_lease_available(now)).order_by("created_at", "pk"))
            event = None
            for candidate in candidates[:100]:
                # Keep creation ahead of closure for the same ticket.
                if InboxEvent.objects.filter(ticket_id=candidate.ticket_id, pk__lt=candidate.pk,
                        delivered_at__isnull=True, failed_at__isnull=True).exists():
                    continue
                event = candidate
                break
            if event is None:
                break
            token = uuid4().hex
            event.lease_token = token
            event.lease_until = now + timedelta(seconds=90)
            event.attempts += 1
            event.save(update_fields=["lease_token", "lease_until", "attempts"])
        body = event.body.encode("utf-8")
        signature = hmac.new(settings.WA_WEBHOOK_SECRET.encode(), body, hashlib.sha256).hexdigest()
        success = False
        try:
            response = requests.post(settings.WA_WEBHOOK_URL, data=body,
                headers={"Content-Type": "application/json", "X-Signature": signature},
                timeout=10, allow_redirects=False)
            success = response.status_code == 200
        except requests.RequestException:
            logger.warning("Inbox delivery failed for event %s", event.pk)
        updates = {"lease_token": "", "lease_until": None}
        if success:
            updates["delivered_at"] = timezone.now()
        elif event.attempts >= len(RETRY_SECONDS):
            updates["failed_at"] = timezone.now()
            logger.error("Inbox delivery exhausted retries for event %s", event.pk)
        else:
            updates["next_attempt_at"] = max(timezone.now() + timedelta(seconds=1),
                event.created_at + timedelta(seconds=RETRY_SECONDS[event.attempts]))
        changed = InboxEvent.objects.filter(pk=event.pk, lease_token=token).update(**updates)
        delivered += int(success and bool(changed))
    return delivered


def models_lease_available(now):
    from django.db.models import Q
    return Q(lease_until__isnull=True) | Q(lease_until__lte=now)
