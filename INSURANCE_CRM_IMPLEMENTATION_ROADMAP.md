# Insurance CRM – Production Scalability Implementation Roadmap

**Document Version:** 2.0.0 (Post-Review Hardened)  
**Status:** DRAFT – PENDING PHASE 1 APPROVAL  
**Date:** November 23, 2026  
**Target Scale:** 100,000+ Support Tickets, 500,000+ Clients, 1,000,000+ Policies, 10,000 Tickets/Day, 500–1,000 Concurrent Users  
**Associated Documents:**
- `INSURANCE_CRM_DATABASE_MIGRATION_PLAN.md` (v2.0.0)
- `INSURANCE_CRM_LOAD_TEST_PLAN.md` (v1.0.0)
- `INSURANCE_CRM_SECURITY_HARDENING_PLAN.md` (v2.0.0)
- `INSURANCE_CRM_BACKUP_RECOVERY_PLAN.md` (v2.0.0)

---

## 1. Executive Summary & Audit Verification

This implementation roadmap defines the engineering actions required to transition the Insurance CRM from an in-development prototype to a high-concurrency, enterprise-grade production platform.

### Audit Findings Verification Summary

Every critical and high-severity finding from `INSURANCE_CRM_SCALABILITY_AUDIT_REPORT.md` was independently verified against the codebase:

1. **`ticket_no_seq` Missing Migration (Verified):**
   - *File:* `backend/tickets/models.py:138`
   - *Status:* CONFIRMED BLOCKER. `SELECT nextval('ticket_no_seq')` fails on any clean database deployment.
2. **Missing Database Indexes (Verified):**
   - *File:* `backend/tickets/models.py`, `backend/clients/models.py`, `backend/policies/models.py`
   - *Status:* CONFIRMED CRITICAL. Zero indexes exist on `status`, `created_at`, `priority`, `ticket_type`, `renewal_date`, `discarded_at`, `email`, and `phone`.
3. **Frontend Memory Crash via `fetchAllPages` (Verified):**
   - *File:* `frontend/src/lib/api.ts:103`, `PipelineView.tsx:106`, `RenewalPipelineView.tsx:102`, `ChangesPipelineView.tsx:108`, `BinderPipeline.tsx:126`
   - *Status:* CONFIRMED CRITICAL. Fanning out 1,000 parallel requests to load 100,000 records freezes client browser memory.
4. **Notification Polling N+1 Query Storm (Verified):**
   - *File:* `frontend/src/components/AppLayout.tsx:26`, `backend/tickets/serializers.py:185-306`
   - *Status:* CONFIRMED CRITICAL. Polling every 10 seconds with dynamic regex and subqueries triggers 500–1,500 DB queries/sec across 500 users.
5. **Synchronous SMTP Blocking in HTTP Thread (Verified):**
   - *File:* `backend/tickets/models.py:151`, `backend/tickets/email_services.py:134`
   - *Status:* CONFIRMED CRITICAL. Direct socket connection to Gmail SMTP during `Ticket.save()` blocks web worker threads for 2–5 seconds per submission.
6. **Unauthenticated WhatsApp Webhook (Verified):**
   - *File:* `backend/whatsapp/views.py:20-80`
   - *Status:* CONFIRMED SECURITY HOLE. GET verification fails to validate `hub.verify_token`; POST verification lacks `X-Hub-Signature-256` HMAC validation.
7. **Client ID 6-Hex UUID Collision (Verified):**
   - *File:* `backend/clients/models.py:26`
   - *Status:* CONFIRMED CRITICAL INTEGRITY RISK. At 500,000 clients, collision rate is mathematically ~100% on a 16.7M key space.
8. **Document Storage Infrastructure Absent (Verified):**
   - *File:* Entire repository
   - *Status:* CONFIRMED GAP. No file models, endpoints, or S3/Blob storage exist.

---

## 2. Master Implementation Phases

```
┌─────────────────────────────────────────────────────────────────────────────────┐
│                      PHASED IMPLEMENTATION TIMELINE                             │
└─────────────────────────────────────────────────────────────────────────────────┘
 [Phase 1: DB & Integrity]  ──▶ [Phase 2: Celery & Caching] ──▶ [Phase 3: Query & API]
      (Weeks 1-2)                      (Weeks 3-4)                    (Weeks 5-6)
           │                                                               │
           ▼                                                               ▼
 [Phase 4: Security]        ──▶ [Phase 5: Frontend Scale]   ──▶ [Phase 6: Storage & Docs]
      (Week 7)                         (Weeks 8-9)                    (Week 10)
           │                                                               │
           ▼                                                               ▼
 [Phase 7: Deployment]      ──▶ [Phase 8: Load Testing]     ──▶ [Production Cutover]
      (Weeks 11-12)                    (Weeks 13-14)                  (Week 15)
```

---

## 3. Detailed Work Breakdown by Domain

### Domain 1: PostgreSQL Schema, Migrations & Indexing
- **Primary Goal:** Eliminate full-table scans, guarantee sequence existence, and enable sub-50ms query response times at 100k+ tickets and 500k+ clients.
- **Key Actions:**
  1. Create a safe migration establishing `ticket_no_seq` sequence initialized safely using `IF NOT EXISTS` and synced to `MAX(ticket_no)`.
  2. Implement non-atomic migrations (`atomic = False`) creating single-column and composite indexes `CONCURRENTLY` to avoid write table locks.
  3. Change `Ticket.client` and `Policy.client` from `CASCADE` to `models.PROTECT`.
  4. Add relational ForeignKeys (`quote_user`, `binder_user`) on `Binder` model.
- **Reference Doc:** Detailed in `INSURANCE_CRM_DATABASE_MIGRATION_PLAN.md`.

### Domain 2: Ticket Numbering & Scalable Auto-Assignment
- **Issue Reference:** `backend/tickets/models.py:133-141`, `backend/tickets/services.py:87-209`
- **Root Cause:**
  - 5-digit zero-padded ticket number (`INS-00043`) caps out at 99,999 tickets.
  - `auto_assign_ticket()` runs up to 4 sequential full-table aggregations (`COUNT` across all active tickets in DB) to find agent workload.
- **Proposed Solution:**
  1. Expand ticket formatting width to 7 digits (`INS-0100000`), automatically handling up to 10,000,000 tickets.
  2. Implement a dedicated `AgentWorkloadCounter` table or Redis hash tracking each agent's active ticket count in real time (`INCR` on assignment, `DECR` on completion).
  3. Replace full-table aggregation queries with an $O(1)$ lookup against the workload tracker.
  4. For fallback assignment, use an indexed query with `select_for_update(skip_locked=True)` to prevent concurrent double-assignments.
- **Risk Level:** Medium.

### Domain 3: Client & Policy ID Generation & Non-Destructive Duplicate Handling
- **Issue Reference:** `backend/clients/models.py:24-28`, `backend/tickets/insurance_form_views.127-140`
- **Root Cause:**
  - `f"CL-{uuid.uuid4().hex[:6].upper()}"` provides only 16.7M combinations, guaranteeing collisions at 500,000 records.
  - `Client.email` has no unique constraint, leading to duplicate customer profiles on concurrent form submissions.
- **Strict Non-Destructive Directives:**
  1. **DO NOT automatically merge or delete duplicate customer records.** Existing duplicates remain preserved as-is.
  2. Transition client ID generation to sequence-backed format: `CL-{nextval('client_id_seq'):08d}`. Existing `CL-XXXXXX` IDs remain untouched.
  3. Pre-migration discovery script reports all duplicate candidate groups for staff review.
  4. Uniqueness for future records enforced via conditional partial unique index (`WHERE is_legacy_duplicate = FALSE`).
- **Risk Level:** Medium (Safe non-destructive approach).

### Domain 4: Efficient API Pagination, Filtering & Searching
- **Issue Reference:** `frontend/src/lib/api.ts:103-137`, `backend/common/pagination.py:1-8`
- **Root Cause:**
  - `fetchAllPages()` circumvents backend pagination by fetching all pages in parallel.
  - `BinderViewSet.list()` overrides pagination completely, serializing all binders into one massive JSON response.
- **Proposed Solution:**
  1. Remove `fetchAllPages()` from frontend and deprecate the utility.
  2. Implement cursor-based pagination (`CursorPagination`) for infinite scroll streams (Activity Log, Notifications).
  3. Enforce strict `page_size` limits across all ViewSets (default 20, max 100). Restore standard pagination on `BinderViewSet`.
  4. Implement PostgreSQL Full-Text Search (`SearchVector`) with GIN indexing for customer name/email/ticket search, replacing slow `LIKE '%...%'` queries.
- **Risk Level:** Medium.

### Domain 5: Dashboard & Notification Query Optimization
- **Issue Reference:** `backend/tickets/views.py:140-281`, `backend/tickets/serializers.py:185-306`
- **Root Cause:**
  - `/api/tickets/stats/` executes 35–45 queries per load (including a 6-month loop with 5 queries per iteration).
  - `NotificationSerializer` executes dynamic message regex parsing and queries `TicketActivity` for every notification row.
- **Proposed Solution:**
  1. Refactor dashboard monthly trends to use a single SQL aggregation query with PostgreSQL `FILTER` clauses.
  2. Cache aggregated dashboard metrics in Redis with a 15-minute TTL, invalidated selectively on status change.
  3. Denormalize notification rows: store `ticket_id`, `actor_id`, and `ticket_no` directly on the `Notification` table at write time, eliminating N+1 lookups during serialization.
  4. Replace 10-second polling in `AppLayout.tsx` with a lightweight `/api/notifications/unread-count/` endpoint polled at 30-second intervals.
- **Risk Level:** Medium.

### Domain 6: Background Task Processing (Celery & Redis)
- **Proposed Solution:**
  1. Integrate **Celery 5.4+** with **Redis 7+** as the message broker and result backend.
  2. Implement Celery Beat for scheduled jobs (`send_renewal_reminders`, `discard_overdue_renewals`).
  3. Configure Celery worker concurrency with `gevent` or `prefork` pool (concurrency: 8).
  4. Establish retry policies with exponential backoff for transient network failures.

### Domain 7: Email & WhatsApp Delivery Reliability
- **Proposed Solution:**
  1. Offload all email dispatch to Celery task: `send_branded_email_task.delay(...)`.
  2. Offload WhatsApp outbound dispatch to Celery task: `send_whatsapp_message_task.delay(...)`.
  3. `Ticket.save()` returns immediately upon database commit (`transaction.on_commit()`).
  4. Implement an `OutboundMessageLog` model tracking message status (`PENDING`, `SENT`, `FAILED`, `DELIVERED`).

### Domain 8: WhatsApp Webhook Security (HMAC-SHA256 & Outage Resilience)
- **Issue Reference:** `backend/whatsapp/views.py:20-80`
- **Proposed Solution:**
  1. Fix Meta webhook GET verification: validate `hub.verify_token` and `hub.mode == 'subscribe'`.
  2. Compute expected HMAC-SHA256 using `WHATSAPP_APP_SECRET` against raw `request.body` bytes and compare using `hmac.compare_digest`.
  3. Idempotency: Deduplicate events via `WhatsAppProcessedMessage` tracking `wamid`.
  4. Outage Resilience: If Redis/Celery is down, persist raw event into PostgreSQL `WhatsAppInboundBuffer` table so no incoming customer message is lost. Return HTTP 200 in < 50ms.
- **Reference Doc:** Detailed in `INSURANCE_CRM_SECURITY_HARDENING_PLAN.md`.

### Domain 9: Authentication, Authorization & API Security
- **Issue Reference:** `backend/common/permissions.py`, `backend/tickets/views.py`
- **Proposed Solution:**
  1. Attach `IsAdminOrAssignedAgent` to `TicketViewSet.permission_classes`.
  2. Lock down `auto_assign_all` action with `permission_classes = [IsAdminRole]`.
  3. Restrict `BinderViewSet` queryset using relational ForeignKeys (`quote_user`, `binder_user`).
  4. Transition `django-ratelimit` cache backend to Redis (`django_redis.cache.RedisCache`).
  5. Mandate `DJANGO_SECRET_KEY` in environment variables; eliminate fallback in production.
- **Reference Doc:** Detailed in `INSURANCE_CRM_SECURITY_HARDENING_PLAN.md`.

### Domain 10: Document Storage & Attachment Security
- **Proposed Solution:**
  1. Create `TicketAttachment` and `PolicyDocument` models.
  2. Direct client-to-S3 presigned upload URLs with `Content-Length-Range` verification (max 25MB).
  3. Content inspection pipeline: verify actual S3 file size, validate magic bytes (MIME sniffing via `python-magic`), and scan for malware via ClamAV / AWS GuardDuty.
  4. Presigned download URLs with 15-minute expiration; log access to `DocumentAccessLog`.
- **Risk Level:** Medium.

### Domain 11: Automated PostgreSQL Backups, WAL Archiving & PITR
- **Proposed Solution:**
  1. Implement automated continuous WAL archiving to S3 (< 5 min RPO) and daily physical snapshots via `pgBackRest` (< 60 min RTO).
  2. **Immutable Backups:** Configure **S3 Object Lock in Compliance Mode** (30 days); IAM role for application server explicitly DENIES `s3:DeleteObject`.
  3. Change `Ticket.client` and `Policy.client` foreign key constraint from `CASCADE` to `models.PROTECT`.
  4. Automated weekly restore rehearsal into ephemeral staging database.
- **Reference Doc:** Detailed in `INSURANCE_CRM_BACKUP_RECOVERY_PLAN.md`.

### Domain 12: Production Deployment (Docker, Gunicorn, Nginx, PostgreSQL)
- **Proposed Solution:**
  1. Multi-stage production `Dockerfile` for Django backend (Python 3.12-slim, non-root user).
  2. Multi-stage production `Dockerfile` for React frontend (Vite build -> Nginx alpine static host).
  3. Production `docker-compose.prod.yml` coordinating `web` (Gunicorn gthread), `celery_worker`, `celery_beat`, `redis`, `pgbouncer`, and `nginx`.
- **Risk Level:** Medium.

### Domain 13: Monitoring, Logging, Error Tracking & Connection Management
- **Proposed Solution:**
  1. Deploy **PgBouncer** connection pooler: limit Django connections to 20 per pod, multiplexed into 50 PostgreSQL server connections.
  2. Set `CONN_MAX_AGE = 60` and `CONN_HEALTH_CHECKS = True` in Django settings.
  3. Integrate structured JSON logging and Sentry for error tracing.
- **Risk Level:** Low.

### Domain 14: Horizontal Scaling & Infrastructure Planning
- **Proposed Solution:**
  1. Stateless Application Pods scaling from 2 to 10 instances behind an Application Load Balancer.
  2. Database Read Replica routing reporting and dashboard reads to replica.
  3. Cloudflare CDN proxying static frontend assets.

---

## 4. Phase 1 Pre-Flight Approval Checklist

Before requesting implementation approval, the following 10 pre-flight items are formally satisfied:

1. **Exact Migration Sequence:** `tickets.0019` (sequence) -> `tickets.0020` (concurrent ticket indexes) -> `clients.0003` (concurrent client indexes) -> `clients.0004` (client ID seq) -> `tickets.0021` (protect FK) -> `tickets.0022` (relational binder users).
2. **Database Schema Changes:** Outlined in full SQL / Python specifications in `INSURANCE_CRM_DATABASE_MIGRATION_PLAN.md`.
3. **Pre-Migration Health Checks:** Disk space check (>25% free), active connection check, sequence name verification.
4. **Duplicate-Data Analysis:** Read-only inspection queries established; zero automated deletions or merges.
5. **Index Creation Strategy:** All indexes created using `CONCURRENTLY` under `atomic = False` (zero write locks).
6. **Production Backup Verification:** Snapshot verified non-zero and checksum validated before running migrations.
7. **Rollback SQL & Django Strategy:** Explicit down-migrations and raw `DROP INDEX CONCURRENTLY` scripts provided.
8. **Staging Test Procedure:** Restore production dump to staging, run `migrate`, verify ticket/client CRUD operations.
9. **Post-Migration Integrity Checks:** Verify sequence generation, verify index validity (`indisvalid = true`), verify FK protection.
10. **Table Locking Assessment:** All migration steps require only `AccessShareLock` or `ShareUpdateExclusiveLock`. **Zero downtime required.**

---

## 5. Acceptance Criteria for Production Sign-Off

The system will only be classified as **PRODUCTION READY** when:
1. Load testing verifies **500–1,000 concurrent users** achieving **p95 response time < 500ms** with **0.00% error rate**.
2. Total record count in database exceeds **100,000 tickets**, **500,000 clients**, and **1,000,000 policies** without query degradation.
3. Burst creation test verifies **50 tickets submitted concurrently** with 100% success and unique sequential numbering.
4. Webhook testing confirms 100% rejection of unsigned WhatsApp payloads and < 50ms response for signed payloads.
5. Automated backup restore rehearsal succeeds from cold backup to functional database in < 30 minutes.
