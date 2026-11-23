# Insurance CRM – Application Security Hardening Plan

**Document Version:** 2.0.0 (Post-Review Hardened)  
**Status:** DRAFT – PENDING PHASE 1 APPROVAL  
**Date:** November 23, 2026  
**Compliance Standards:** SOC 2 Type II, PIPEDA, Provincial Insurance Broker Privacy Mandates  
**Scope:** Authentication, Object-Level Authorization, WhatsApp Webhook Reliability, S3 Document Security, Anti-Malware Pipeline, Outage Fallback  

---

## 1. Security Vulnerability Matrix & Hardening Architecture

| Vulnerability ID | Affected File & Line | Severity | Verified Flaw | Hardening Architecture |
| :--- | :--- | :---: | :--- | :--- |
| **SEC-01A** | `backend/whatsapp/views.py:20-41` | **CRITICAL** | Webhook GET verification does NOT validate `hub.verify_token` or `hub.mode`. | Strict constant-time string comparison of `hub.verify_token` against `WHATSAPP_VERIFY_TOKEN`. |
| **SEC-01B** | `backend/whatsapp/views.py:43-80` | **CRITICAL** | Webhook POST lacks HMAC-SHA256 signature verification (`X-Hub-Signature-256`). | Timing-safe HMAC-SHA256 validation computed against unparsed raw request bytes. |
| **SEC-01C** | `backend/whatsapp/views.py:82` | **HIGH** | Inbound webhook events lack duplicate protection and queue durability. | Idempotency deduplication via `WhatsAppMessageLog` (`wamid`) + DB buffer fallback if Redis fails. |
| **SEC-02** | `backend/tickets/views.py:41` | **HIGH** | `IsAdminOrAssignedAgent` defined but never attached to `TicketViewSet.permission_classes`. | Enforce object-level permission check on all ticket mutations and detail retrievals. |
| **SEC-03** | `backend/tickets/views.py:421` | **CRITICAL** | `auto_assign_all` has no role restriction; any agent can trigger bulk ticket reassignments. | Add `permission_classes = [IsAdminRole]` to `auto_assign_all`. |
| **SEC-04** | `backend/tickets/views.py:480` | **HIGH** | `BinderViewSet` exposes all firm binders; username string matching used for filtering. | Add relational ForeignKeys (`quote_user`, `binder_user`) on `Binder`; filter by relational user ID. |
| **SEC-05** | Document Storage (New) | **HIGH** | Potential exposure of private insurance policies, driver's licenses, and inspection photos. | Private S3 buckets, presigned URLs, magic byte MIME inspection, and ClamAV malware scanning. |

---

## 2. WhatsApp Webhook Security & High-Reliability Architecture

```
                                [Meta WhatsApp Cloud API]
                                            │
                                            ▼ (HTTPS POST with X-Hub-Signature-256)
                                 [Nginx Reverse Proxy]
                                            │
                                            ▼
                             [WhatsAppWebhookView.post]
                                            │
                             ┌──────────────┴──────────────┐
                             │ 1. Validate HMAC-SHA256    │
                             │    against request.body     │
                             └──────────────┬──────────────┘
                                            │ (If Valid)
                             ┌──────────────┴──────────────┐
                             │ 2. Check Idempotency Table  │
                             │    (Deduplicate 'wamid')    │
                             └──────────────┬──────────────┘
                                            │ (If Not Processed)
                             ┌──────────────┴──────────────┐
                             │ 3. Durable Queue Ingestion  │
                             └──────────────┬──────────────┘
                                            │
                   ┌────────────────────────┴────────────────────────┐
                   ▼ (Primary: Redis & Celery Healthy)               ▼ (Fallback: Redis/Celery Outage)
         [Celery Task Queue]                               [PostgreSQL: WhatsAppInboundBuffer]
         (Async Message Processing)                         (Durable Raw Event Storage)
                   │                                                 │
                   ▼                                                 ▼ (When Recovered)
       [Return HTTP 200 in <50ms]                         [Celery Worker Drains Buffer]
```

### 2.1 Meta Webhook GET Verification Fix
In `backend/whatsapp/views.py:20-41`, the current implementation fails to check the verification token.
#### Corrected Secure Implementation
```python
class WhatsAppWebhookView(APIView):
    permission_classes = [AllowAny]

    def get(self, request):
        """Handle Meta webhook verification handshake."""
        verify_token = getattr(settings, "WHATSAPP_VERIFY_TOKEN", "")
        mode = (request.GET.get("hub.mode") or "").strip()
        token = (request.GET.get("hub.verify_token") or "").strip()
        challenge = request.GET.get("hub.challenge") or ""

        # Strictly enforce both mode == 'subscribe' AND exact token equality
        if mode == "subscribe" and hmac.compare_digest(token, verify_token):
            logger.info("WhatsApp webhook verified successfully.")
            return HttpResponse(challenge, status=200, content_type="text/plain")

        logger.warning("WhatsApp webhook verification failed: invalid token or mode.")
        return Response("Verification failed", status=status.HTTP_403_FORBIDDEN)
```

### 2.2 Webhook POST HMAC-SHA256 Signature Verification
Must compute HMAC over the raw request bytes (`request.body`) using the application secret.

```python
    def _is_signature_valid(self, request) -> bool:
        app_secret = getattr(settings, "WHATSAPP_APP_SECRET", "")
        if not app_secret:
            logger.error("WHATSAPP_APP_SECRET is not configured.")
            return False

        signature_header = request.META.get("HTTP_X_HUB_SIGNATURE_256", "")
        if not signature_header or not signature_header.startswith("sha256="):
            return False

        expected_sig = signature_header[7:]
        computed_sig = hmac.new(
            key=app_secret.encode("utf-8"),
            msg=request.body,  # Raw unparsed request body bytes
            digestmod=hashlib.sha256
        ).hexdigest()

        return hmac.compare_digest(expected_sig, computed_sig)
```

### 2.3 Idempotency & Duplicate-Event Protection
Meta frequently retries webhook delivery upon minor network latency. The CRM must ensure duplicate webhooks do not trigger duplicate notes or automated responses.

#### Idempotency Table (`whatsapp_processedmessage`)
```python
class WhatsAppProcessedMessage(models.Model):
    wamid = models.CharField(max_length=128, unique=True, db_index=True)
    sender_phone = models.CharField(max_length=25)
    received_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        indexes = [
            models.Index(fields=['wamid']),
            models.Index(fields=['received_at']),
        ]
```

### 2.4 Durable Queue Acceptance & Outage Resilience
If Redis or Celery experiences an outage, incoming customer messages must **never be lost**.

```python
    def post(self, request):
        if not self._is_signature_valid(request):
            return Response("Invalid signature", status=status.HTTP_403_FORBIDDEN)

        payload = request.data
        # Extract message ID for fast deduplication check
        wamid = self._extract_message_id(payload)
        if wamid and WhatsAppProcessedMessage.objects.filter(wamid=wamid).exists():
            # Already accepted and processed: acknowledge immediately
            return Response("ALREADY_PROCESSED", status=status.HTTP_200_OK)

        # Primary: Enqueue to Celery
        enqueued = False
        try:
            from whatsapp.tasks import process_whatsapp_webhook_task
            process_whatsapp_webhook_task.delay(payload)
            enqueued = True
        except Exception as queue_exc:
            logger.error(f"Celery/Redis unavailable. Falling back to DB buffer: {queue_exc}")

        # Fallback: Persist in PostgreSQL buffer if queue broker is down
        if not enqueued:
            from whatsapp.models import WhatsAppInboundBuffer
            WhatsAppInboundBuffer.objects.create(
                payload=payload,
                status="PENDING_QUEUE"
            )

        # Meta requires acknowledgment in < 3 seconds
        return Response("EVENT_RECEIVED", status=status.HTTP_200_OK)
```

---

## 3. Authorization & Object-Level Permission Matrix

### 3.1 Audit of All `TicketViewSet` Endpoints & Custom Actions

| Action / Endpoint | Method | Required Role | Required Permission Class | Object-Level Verification |
| :--- | :---: | :---: | :--- | :--- |
| `/api/tickets/` (List) | GET | All | `IsAuthenticated` | `get_queryset()` scopes Agent to `assigned_to=user`. |
| `/api/tickets/{id}/` | GET | All | `IsAuthenticated`, `IsAdminOrAssignedAgent` | Validates `obj.assigned_to == request.user`. |
| `/api/tickets/{id}/` | PATCH/PUT | All | `IsAuthenticated`, `IsAdminOrAssignedAgent` | Non-admin cannot reassign to other users. |
| `/api/tickets/{id}/` | DELETE | Admin Only | `IsAdminRole` | Managers and Agents explicitly forbidden. |
| `/api/tickets/{id}/change_status/` | POST | All | `IsAuthenticated`, `IsAdminOrAssignedAgent` | Agent can only advance assigned tickets. |
| `/api/tickets/{id}/notes/` | GET/POST | All | `IsAuthenticated`, `IsAdminOrAssignedAgent` | Cannot view or post notes on other agents' tickets. |
| `/api/tickets/{id}/activities/` | GET | All | `IsAuthenticated`, `IsAdminOrAssignedAgent` | Timeline isolated to assigned agent. |
| `/api/tickets/{id}/auto_assign/` | POST | Admin/Mgr | `IsAdminOrManagerNoDelete` | Restricts manual re-trigger of assignment. |
| `/api/tickets/auto_assign_all/` | POST | **Admin Only** | **`IsAdminRole` (CRITICAL FIX)** | **Secured against unauthorized bulk reassignment.** |
| `/api/binders/` (List) | GET | All | `IsAuthenticated` | **Scoped via relational `quote_user` / `binder_user`.** |

### 3.2 Relational Authorization for Binders (No Username Strings)
In `backend/tickets/views.py:480`, replace username string filtering with database ForeignKeys:
```python
class BinderViewSet(ModelViewSet):
    serializer_class = BinderSerializer
    permission_classes = [IsAuthenticated, DenyDeleteForManager]

    def get_queryset(self):
        user = self.request.user
        role = getattr(user, "role", "").upper()
        qs = Binder.objects.select_related("binder_created_by", "quote_user", "binder_user")

        if role in {"ADMIN", "MANAGER"} or user.is_staff:
            return qs

        # Relational check: Agent must be the creator, quote agent, or binding agent
        return qs.filter(
            Q(binder_created_by=user) |
            Q(quote_user=user) |
            Q(binder_user=user)
        ).distinct()
```

### 3.3 Independent Role Test Matrix
Prior to production sign-off, verify the following role test matrix:

| Scenario | Super Admin | Admin | Manager | Agent | Expected Enforcement |
| :--- | :---: | :---: | :---: | :---: | :--- |
| View Unassigned Tickets | ALLOW | ALLOW | ALLOW | DENY (404/Empty) | Agent sees only self-assigned tickets. |
| View Other Agent's Tickets | ALLOW | ALLOW | ALLOW | DENY (403/404) | Strict cross-agent isolation. |
| Delete Ticket | ALLOW | ALLOW | DENY (403) | DENY (403) | `DenyDeleteForManager` enforced. |
| Call `auto_assign_all` | ALLOW | ALLOW | DENY (403) | DENY (403) | Bulk operations restricted to Admin. |
| View All Binders | ALLOW | ALLOW | ALLOW | SCOPED | Agent only sees related binders. |

---

## 4. End-to-End Document Storage & Attachment Security

### 4.1 Storage Architecture: Amazon S3 / Cloudflare R2
1. **Private S3 Bucket:**
   - S3 Block Public Access enabled for all 4 settings (`BlockPublicAcls`, `IgnorePublicAcls`, `BlockPublicPolicy`, `RestrictPublicBuckets`).
   - Default encryption: **AWS KMS Customer Managed Key (CMK)** with automatic annual key rotation.
   - S3 Bucket Policy: Only IAM Role assumed by production ECS/EC2 instances has read/write access.

### 4.2 Multi-Stage Secure Upload Workflow
```
[Client Browser]
       │
       ├─ 1. Request Upload Authorization: GET /api/attachments/presign-upload/
       ▼    (Verifies user has edit permission on target ticket)
[Django API Server]
       │
       ├─ 2. Generates S3 Presigned PUT URL:
       ▼    - Enforces max size 25MB (Content-Length-Range)
            - Enforces expected MIME whitelist (PDF, PNG, JPG)
            - Key points to quarantine prefix: /unverified/{uuid}/{filename}
[Client Browser]
       │
       ├─ 3. Direct HTTP PUT of binary file directly to S3 Quarantine
       ▼
[AWS S3 / Cloudflare R2 (Quarantine Prefix)]
       │
       ├─ 4. Client notifies API: POST /api/attachments/verify-upload/
       ▼
[Celery Background Security Worker]
       │
       ├─ a. Head Object: Verify actual file size on S3 (reject 0-byte or >25MB)
       ├─ b. Magic Byte Sniffing (python-magic): Inspect file signature
       │     - Rejects disguised executables, scripts, HTML/SVG with embedded JS
       ├─ c. Anti-Malware Scan (ClamAV daemon / AWS GuardDuty)
       │     - If infected: delete S3 object, alert Admin
       │     - If clean: move S3 object to /verified/{uuid}/{filename}
       ▼
[Database Record Created (TicketAttachment)]
```

### 4.3 Time-Limited Presigned Download & Revocation
- **Authorized Download (`GET /api/attachments/{id}/download/`):**
  1. Checks `has_object_permission` on related ticket.
  2. Generates presigned GET URL with **15-minute expiration** (`ExpiresIn=900`).
  3. Records audit log in `DocumentAccessLog`.
- **Instant Revocation:** If a document is quarantined or deleted, deleting the S3 object immediately invalidates all existing presigned URLs (subsequent requests to S3 return 404/403).

---

## 5. Secret Management & Transport Security

1. **Zero Secret Hardcoding:**
   - Eliminate `"django-insecure-change-me"` fallback in production.
   - Container entrypoint verifies all mandatory secrets exist at boot: `DJANGO_SECRET_KEY`, `POSTGRES_PASSWORD`, `WHATSAPP_ACCESS_TOKEN`, `WHATSAPP_APP_SECRET`.
2. **Cookie Attributes:**
   - `AUTH_ACCESS_COOKIE`: `HttpOnly=True`, `Secure=True`, `SameSite=Lax`, `Path=/`.
   - `CSRF_COOKIE`: `HttpOnly=False` (accessible to Axios), `Secure=True`, `SameSite=Lax`.
3. **Distributed Rate Limiting via Redis:**
   - Configure `django-redis` cache backend.
   - Public quote forms: 10 requests / minute per IP.
   - Authentication endpoint: 5 attempts / minute per IP (prevents credential stuffing).
