import logging
import threading

from django.db import transaction
from django.db.models.signals import post_save
from django.dispatch import receiver

from users.models import User
from .models import Ticket, TicketActivity, Notification
from .services import auto_assign_ticket

logger = logging.getLogger(__name__)


# -----------------------------------------
# POST SAVE SIGNAL
# Runs AFTER a ticket is saved
# Used for:
# 1) Logging ticket creation
# 2) Auto assigning agent
# 3) In-app notifications for admins
# 4) WhatsApp notifications (async, post-commit)
# -----------------------------------------

@receiver(post_save, sender=Ticket)
def handle_ticket_post_save(sender, instance, created, **kwargs):

    from .inbox import enqueue_event, TERMINAL
    if instance.public_form:
        if created:
            enqueue_event(instance, "request.created")
            if instance.status in TERMINAL:
                enqueue_event(instance, "request.closed")
        elif (getattr(instance, "_old_status", None) not in TERMINAL
              and instance.status in TERMINAL
              and (kwargs.get("update_fields") is None or "status" in kwargs["update_fields"])):
            enqueue_event(instance, "request.closed")

    if created and instance.public_form:
        # A customer submission must not fail because assignment or an admin
        # notification fails. Run these only after the ticket and outbox commit.
        ticket_id = instance.pk
        transaction.on_commit(lambda: _finish_public_ticket(ticket_id), robust=True)
    elif created:
        _record_created_ticket(instance)

    # WhatsApp notifications are dispatched after commit.
    from django.conf import settings
    if not (instance.public_form and settings.WA_WEBHOOK_URL and settings.WA_WEBHOOK_SECRET):
        _schedule_whatsapp_notification(instance, created)


def _record_created_ticket(instance):
    TicketActivity.objects.create(ticket=instance, message="Ticket created.")
    if not instance.assigned_to:
        auto_assign_ticket(instance)
    _notify_admins_of_creation(instance)


def _finish_public_ticket(ticket_id):
    instance = Ticket.objects.get(pk=ticket_id)
    for step in (
        lambda: TicketActivity.objects.create(ticket=instance, message="Ticket created."),
        lambda: auto_assign_ticket(instance) if not instance.assigned_to_id else None,
        lambda: _notify_admins_of_creation(instance),
    ):
        try:
            with transaction.atomic():
                step()
        except Exception:
            logger.exception("Post-creation work failed for ticket %s", ticket_id)


def _notify_admins_of_creation(instance):
    admin_ids = list(User.objects.filter(role="ADMIN").values_list("id", flat=True))
    Notification.objects.bulk_create([
        Notification(user_id=admin_id, ticket=instance,
                     message=f"New ticket created: {instance.ticket_no}")
        for admin_id in admin_ids
    ])


def _schedule_whatsapp_notification(instance, created):
    """
    Register a lightweight daemon thread to fire after the current DB
    transaction commits. Safe to call from any code path — if there is
    no active transaction the callback runs immediately (Django default).
    """
    # Snapshot values now; the instance may be mutated later in the
    # same request before the thread actually runs.
    old_status = getattr(instance, "_old_status", None)
    new_status = instance.status
    phone = getattr(instance.client, "phone", None) if getattr(instance, "client", None) else None
    first_name = getattr(instance.client, "first_name", "") if getattr(instance, "client", None) else ""
    ticket_no = instance.ticket_no
    ticket_type_display = instance.get_ticket_type_display()
    from django.conf import settings
    frontend_url = (getattr(settings, "FRONTEND_URL", "http://localhost:5173") or "").strip().rstrip("/")
    if frontend_url and not frontend_url.startswith(("http://", "https://")):
        frontend_url = f"https://{frontend_url}"

    if not phone:
        return

    def build_message():
        if created:
            links = (
                f"New Business: {frontend_url}/forms/new-business\n"
                f"Renewal: {frontend_url}/forms/renewal\n"
                f"Changes: {frontend_url}/forms/changes\n"
                f"Customer Issue: {frontend_url}/forms/customer-issue\n"
                f"Urgent Request: {frontend_url}/forms/urgent"
            )
            return (
                f"Hello {first_name},\n\n"
                f"We have received your request. Your ticket number is *{ticket_no}* "
                f"({ticket_type_display}).\nWe will get back to you shortly.\n\n"
                f"Helpful Links:\n{links}"
            )
        if old_status and old_status != new_status and new_status == "COMPLETED":
            return (
                f"Hello {first_name},\n\n"
                f"Your ticket *{ticket_no}* has been marked as COMPLETED. "
                f"If you have any further questions, please let us know."
            )
        return None

    msg = build_message()
    if not msg:
        return

    def _send():
        from whatsapp.services import send_whatsapp_message
        try:
            send_whatsapp_message(phone, msg)
        except Exception as exc:
            logger.error(
                "Failed to send WhatsApp notification for ticket %s: %s",
                ticket_no, exc,
            )

    # Schedule after commit so a failed/rolled-back save never fires a
    # notification for a ticket that doesn't exist in the DB yet.
    transaction.on_commit(
        lambda: threading.Thread(target=_send, daemon=True, name=f"wa-notify-{ticket_no}").start()
    )
