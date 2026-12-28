from contextlib import nullcontext
from django.db import IntegrityError, models, router, transaction
from django.utils import timezone
from clients.models import Client
from policies.models import Policy
from users.models import User


class Ticket(models.Model):

    TICKET_TYPES = [
        ("NEW", "New Policy"),
        ("RENEWAL", "Renewal"),
        ("CHANGES", "Changes"),
        ("CANCELLATION", "Cancellation"),
    ]

    STATUS_CHOICES = [
        ("LEAD", "Lead/Inquiry"),
        ("RENEWAL", "Renewal"),
        ("FOLLOW_UP", "Follow Up"),
        ("CHANGES", "Changes"),
        ("COMPLETED", "Completed"),
        ("DISCARDED", "Discarded Leads"),
    ]

    PRIORITY_CHOICES = [
        ("LOW", "Low"),
        ("MEDIUM", "Medium"),
        ("HIGH", "High"),
    ]

    SOURCE_CHOICES = [
        ("WHATSAPP", "WhatsApp"),
        ("WEB", "Website"),
        ("MANUAL", "Manual Entry"),
    ]

    request_reason = models.CharField(max_length=32, blank=True, default="", db_default="", db_index=True)
    public_form = models.BooleanField(default=False)
    form_reference = models.CharField(max_length=255, blank=True, null=True)
    form_phone = models.CharField(max_length=12, blank=True, default="")

    ticket_no = models.CharField(max_length=20, unique=True)

    ticket_type = models.CharField(
        max_length=20,
        choices=TICKET_TYPES
    )

    status = models.CharField(
        max_length=20,
        choices=STATUS_CHOICES,
        default="LEAD"
    )

    priority = models.CharField(
        max_length=10,
        choices=PRIORITY_CHOICES,
        default="MEDIUM"
    )

    client = models.ForeignKey(
        Client,
        on_delete=models.CASCADE,
        related_name="tickets"
    )

    policy = models.ForeignKey(
        Policy,
        on_delete=models.SET_NULL,
        null=True,
        blank=True
    )

    insurance_type = models.CharField(max_length=50)

    details = models.JSONField(default=dict, blank=True)
    additional_notes = models.TextField(blank=True)

    assigned_to = models.ForeignKey(
        User,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="assigned_tickets"
    )

    source = models.CharField(
        max_length=20,
        choices=SOURCE_CHOICES,
        default="MANUAL"
    )


    follow_up_date = models.DateTimeField(null=True, blank=True)
    renewal_date = models.DateField(null=True, blank=True)

    # When the lead was last moved into DISCARDED (for yearly re-approach reminders).
    discarded_at = models.DateTimeField(null=True, blank=True)

    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    # Request-scoped escape hatch used by APIs/serializers to allow controlled
    # reopen from COMPLETED. It is not a DB field.
    _allow_completed_reopen = False

    def save(self, *args, **kwargs):
        """
        Generate `ticket_no` safely under concurrency.
        WhatsApp notifications are dispatched via post_save signal + transaction.on_commit
        so they never block the DB transaction (see tickets/signals.py).
        """
        if not self.request_reason:
            self.request_reason = {"NEW": "new_insurance", "RENEWAL": "renewal",
                                   "CHANGES": "address_change"}.get(self.ticket_type, "")
            if kwargs.get("update_fields") is not None:
                kwargs["update_fields"] = set(kwargs["update_fields"]) | {"request_reason"}
        is_new = self.pk is None
        old_status = None
        if not is_new:
            try:
                old_status = Ticket.objects.get(pk=self.pk).status
            except Ticket.DoesNotExist:
                pass

        # Stash pre-save status so the post_save signal can compare.
        self._old_status = old_status
        # Cancellation tickets are always treated as discarded requests.
        if self.ticket_type == "CANCELLATION":
            self.status = "DISCARDED"

        # Keep completed tickets terminal unless caller explicitly allows reopen
        # (used only for ADMIN-driven updates).
        allow_completed_reopen = bool(getattr(self, "_allow_completed_reopen", False))
        if not is_new and old_status == "COMPLETED" and self.status != "COMPLETED" and not allow_completed_reopen:
            self.status = "COMPLETED"

        # Renewal tickets whose renewal date has passed should be discarded.
        if self.ticket_type == "RENEWAL" and self.renewal_date and self.renewal_date < timezone.localdate():
            self.status = "DISCARDED"

        if not self.ticket_no and is_new:
            prefix = "INS-"
            width = 5
            from django.db import connection
            with connection.cursor() as cursor:
                cursor.execute("SELECT nextval('ticket_no_seq')")
                next_number = cursor.fetchone()[0]
            self.ticket_no = f"{prefix}{next_number:0{width}d}"

        # Track discard transitions for anniversary reminders (agent/admin dashboard).
        if self.status == "DISCARDED" and (is_new or old_status != "DISCARDED"):
            self.discarded_at = timezone.now()
        elif self.status != "DISCARDED" and not is_new and old_status == "DISCARDED":
            self.discarded_at = None

        # Persist the public ticket and its outbox event in one transaction.
        scope = transaction.atomic(using=kwargs.get("using")) if self.public_form else nullcontext()
        with scope:
            result = super().save(*args, **kwargs)

        # Email notifications are handled here. WhatsApp is handled via post_save signal.
        self._trigger_email_notifications(is_new, old_status)
        return result

    def _trigger_email_notifications(self, is_new, old_status):
        import logging
        from tickets.email_services import send_ticket_completion_email, send_ticket_created_email
        
        logger = logging.getLogger(__name__)

        if not getattr(self, "client", None) or not self.client.email:
            return
            
        try:
            if is_new:
                send_ticket_created_email(self)
            elif old_status and old_status != self.status and self.status == "COMPLETED":
                send_ticket_completion_email(self)
        except Exception as e:
            logger.error(f"Failed to trigger email notification for ticket {self.ticket_no}: {e}")


    def __str__(self):
        return self.ticket_no

class TicketActivity(models.Model):

    ticket = models.ForeignKey(
        Ticket,
        on_delete=models.CASCADE,
        related_name="activities"
    )

    user = models.ForeignKey(
        User,
        on_delete=models.SET_NULL,
        null=True,
        blank=True
    )

    message = models.TextField()

    created_at = models.DateTimeField(auto_now_add=True)

    def save(self, *args, **kwargs):
        super().save(*args, **kwargs)
    def __str__(self):
        return f"Activity for {self.ticket.ticket_no}"

class Note(models.Model):

    ticket = models.ForeignKey(
        Ticket,
        on_delete=models.CASCADE,
        related_name="notes"
    )

    agent = models.ForeignKey(
        User,
        on_delete=models.CASCADE
    )

    content = models.TextField()

    created_at = models.DateTimeField(auto_now_add=True)

    def __str__(self):
        return f"Note for {self.ticket.ticket_no}"


class Notification(models.Model):
    """
    Simple in-app notification store (polled by frontend).
    Used to provide "real-time" updates without websockets initially.
    """

    user = models.ForeignKey(User, on_delete=models.CASCADE, related_name="notifications")
    created_by = models.ForeignKey(
        User,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="created_notifications",
    )
    ticket = models.ForeignKey(Ticket, on_delete=models.CASCADE, null=True, blank=True, related_name="notifications")
    message = models.TextField()
    is_read = models.BooleanField(default=False)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-created_at"]

    def __str__(self):
        return f"Notification to {self.user_id}"

class DiscardReopenReminderDismissal(models.Model):
    """
    Per-user "mark as seen" for dashboard discard anniversary reminders.
    Does not change ticket status; only hides the reminder for that user.
    """

    user = models.ForeignKey(
        User,
        on_delete=models.CASCADE,
        related_name="discard_reopen_reminder_dismissals",
    )
    ticket = models.ForeignKey(
        Ticket,
        on_delete=models.CASCADE,
        related_name="discard_reopen_reminder_dismissals",
    )
    # One-year-after-discard anniversary this "seen" applies to (new season = new reminder).
    reminder_anniversary_on = models.DateField()
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["user", "ticket", "reminder_anniversary_on"],
                name="uniq_discard_reopen_reminder_user_ticket_anniv",
            )
        ]

    def __str__(self):
        return f"Dismissal u={self.user_id} t={self.ticket_id}"


class Binder(models.Model):
    PERSON_CHOICES = [
        ("KALPAN", "KALPAN"),
        ("JEEL", "JEEL"),
        ("VATSAL", "VATSAL"),
        ("HARSH", "HARSH"),
        ("PRINCE", "PRINCE"),
        ("FERIL", "FERIL"),
    ]

    TASK_CHOICES = [
        ("PENDING", "Pending"),
        ("COMPLETED", "Completed"),
    ]

    binder_date = models.DateField(default=timezone.localdate)
    quote_person = models.CharField(max_length=150, blank=True)
    binder_person = models.CharField(max_length=150, blank=True)
    binder_created_by = models.ForeignKey(
        User,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="created_binders",
    )
    client_name = models.CharField(max_length=150)
    company_name = models.CharField(max_length=150, blank=True)
    task = models.CharField(max_length=255, choices=TASK_CHOICES, default="PENDING")
    notes = models.TextField(blank=True)

    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    def __str__(self):
        return f"Binder {self.id} - {self.client_name}"


class InboxEvent(models.Model):
    """Durable, signed delivery outbox. A worker retries pending events."""
    ticket = models.ForeignKey(Ticket, on_delete=models.CASCADE, related_name="inbox_events")
    event = models.CharField(max_length=32)
    body = models.TextField()
    attempts = models.PositiveSmallIntegerField(default=0)
    created_at = models.DateTimeField(auto_now_add=True)
    next_attempt_at = models.DateTimeField(db_index=True)
    delivered_at = models.DateTimeField(null=True, blank=True)
    failed_at = models.DateTimeField(null=True, blank=True)
    lease_until = models.DateTimeField(null=True, blank=True)
    lease_token = models.CharField(max_length=32, blank=True, default="")
