# Insurance CRM – Remaining Risks & Technical Debt Assessment

**Document Version:** 2.0.0 (Post-Review Reconciled & Hardened)  
**Status:** DRAFT – PENDING SEPARATE STAGING REHEARSAL AUTHORIZATION  
**Date:** November 23, 2026  
**Auditor Roles:** Senior Software Architect, Database Performance Engineer, DevOps & Security Auditor  
**Scope:** In-Depth Risk Register, Operational Vulnerabilities, Concrete Mitigations, and Staging Gating Preconditions

---

## 1. Executive Summary

This risk register provides an authoritative, reconciled analysis of all technical, architectural, operational, and data safety risks facing the Insurance CRM project.

Every risk has been reviewed against the actual Django repository codebase (`backend/backend/settings.py`, `backend/tickets/insurance_form_views.py`, `backend/whatsapp/services.py`, `backend/tickets/models.py`), PostgreSQL 16 sequence and locking mechanics, and containerized networking boundaries.

---

## 2. Reconciled Risk Severity & Probability Matrix

| Risk ID | Risk Title | Severity | Probability | Primary Vulnerability Location |
| :-: | :--- | :-: | :-: | :--- |
| **R1** | Unmapped Rate-Limit Toggle & False-Positive 429s | **HIGH** | **HIGH** | `backend/tickets/insurance_form_views.py` & `settings.py` |
| **R2** | Staging Email Defaulting to Live SMTP (`smtp.gmail.com`) | **CRITICAL** | **HIGH** | `backend/backend/settings.py` (lines 267–273) |
| **R3** | Hardcoded WhatsApp URL & Outbound Network Egress | **CRITICAL** | **MEDIUM** | `backend/whatsapp/services.py` (line 45) |
| **R4** | Concurrency Latency: Transaction/Row Locks vs. Sequence | **MEDIUM** | **MEDIUM** | `backend/tickets/models.py` (lines 137–140) |
| **R5** | Non-Atomic Migration 0019 Lock Timeouts | **HIGH** | **LOW** | `backend/tickets/migrations/` |
| **R6** | Multi-Node Distributed k6 Identity Partitioning Bounds | **MEDIUM** | **LOW** | `tests/load/k6_crm_master.js` (lines 104–112) |
| **R7** | Memory Fragmentation & Worker Drift During 8-Hr Soak | **MEDIUM** | **MEDIUM** | Gunicorn / Python memory allocator |
| **R8** | Private S3 Storage Presigned URL Latency | **MEDIUM** | **LOW** | AWS IAM / S3 regional endpoints |

```
┌─────────────────────────────────────────────────────────────────────────────────────────┐
│                               RECONCILED RISK MATRIX                                    │
└─────────────────────────────────────────────────────────────────────────────────────────┘
  HIGH PROBABILITY    │ [R1] Rate-Limit Toggle (HIGH)     [R2] Email Default SMTP (CRITICAL)│
                      │                                                                   │
  MEDIUM PROBABILITY  │ [R4] Transaction Locking (MEDIUM) [R3] WhatsApp Network (CRITICAL)  │
                      │ [R7] Soak Memory Drift (MEDIUM)                                   │
                      │                                                                   │
  LOW PROBABILITY     │ [R6] k6 VU Partitioning (MEDIUM)  [R5] Migration 0019 Lock (HIGH)   │
                      │ [R8] S3 Presigned URL (MEDIUM)                                    │
                      └───────────────────────────────────────────────────────────────────
                        LOW / MEDIUM SEVERITY             HIGH / CRITICAL SEVERITY
```

---

## 3. Detailed Technical Risk Register

### [R1] Unmapped Rate-Limit Toggle & False-Positive HTTP 429 Throttling
- **Severity:** High
- **Probability:** High (Guaranteed failure during Test 7 if uncorrected)
- **Technical Root Cause:**
  - In `backend/tickets/insurance_form_views.py` (line 55):
    ```python
    @ratelimit(key="ip", rate="10/m", method="POST", block=True)
    ```
  - Inspection of `backend/backend/settings.py` reveals that **`RATELIMIT_ENABLE` is not defined anywhere in settings**, nor is `DJANGO_RATELIMIT_ENABLE` read from environment variables.
  - `django_ratelimit` defaults to active (`True`) when `RATELIMIT_ENABLE` is absent.
  - Setting `DJANGO_RATELIMIT_ENABLE=False` in environment variables currently has **zero effect** because `settings.py` does not map the environment variable to `RATELIMIT_ENABLE`.
  - In Test 7 (100 tickets/minute arrival rate), requests from the generator IP will be throttled with HTTP 429 after the 10th request within the first 6 seconds.
- **Impact:** False-positive test failure, artificial latency dampening, invalidation of throughput SLAs.
- **Required Mitigation & Code Correction:**
  1. In `backend/backend/settings.py` (upon implementation authorization), explicitly map:
     ```python
     RATELIMIT_ENABLE = _env_bool("DJANGO_RATELIMIT_ENABLE", default=True)
     ```
  2. Crucial Security Boundary: `default=True` guarantees that development, staging, and production retain active rate limiting unless explicitly overridden in the staging load-test runner container.
- **Gating Precondition:** Test staging container startup with `python -c "from django.conf import settings; assert settings.RATELIMIT_ENABLE is False"` before launching Test 7.

---

### [R2] Staging Email Backend Defaulting to Live SMTP (`smtp.gmail.com`)
- **Severity:** Critical
- **Probability:** High (If `DEBUG=False` in staging without explicit overrides)
- **Technical Root Cause:**
  - In `backend/backend/settings.py` (lines 267–273):
    ```python
    if DEBUG and not os.environ.get("EMAIL_HOST"):
        EMAIL_BACKEND = 'django.core.mail.backends.console.EmailBackend'
    else:
        EMAIL_BACKEND = 'django.core.mail.backends.smtp.EmailBackend'
    EMAIL_HOST = os.environ.get("EMAIL_HOST", "smtp.gmail.com")
    ```
  - When running in staging with `DEBUG=False`, Django defaults directly to `smtp.EmailBackend` pointing to `smtp.gmail.com`.
  - If SMTP credentials exist or open egress is permitted, synthetic ticket creations will attempt live connections to Google SMTP.
- **Impact:** Connection timeouts delaying API response times, potential exposure of test payloads to public mail relays.
- **Required Mitigation:**
  1. Staging environment must explicitly configure:
     `EMAIL_BACKEND = "django.core.mail.backends.locmem.EmailBackend"` or route to an in-cluster **Mailpit** container (`EMAIL_HOST = "mailpit"`).
  2. Independent Network Boundary: Staging security group MUST drop all outbound egress traffic to TCP ports 25, 465, and 587.
- **Gating Precondition:** Verify `EMAIL_BACKEND` in staging settings and assert network timeout when attempting outbound port 587 connections from the staging app container.

---

### [R3] Hardcoded WhatsApp API URL & Outbound Network Egress
- **Severity:** Critical
- **Probability:** Medium
- **Technical Root Cause:**
  - Inspection of `backend/whatsapp/services.py` (lines 44–69) reveals:
    ```python
    api_version = _get_whatsapp_api_version()
    url = f"https://graph.facebook.com/{api_version}/{phone_id}/messages"
    ...
    with request.urlopen(req, timeout=10) as response:
        response_body = response.read().decode("utf-8")
    ```
  - **Critical Flaw in Earlier DNS-Only Proposals:** Mapping `graph.facebook.com -> 127.0.0.1` is invalid in containerized environments:
    1. In Docker, `127.0.0.1` routes to the application container's own loopback interface, not the host or another mock container, resulting in `ECONNREFUSED`.
    2. Python's `urllib.request.urlopen` performs **strict TLS certificate verification** against the system CA bundle. A local mock listening on port 443 will fail TLS validation with `ssl.SSLCertVerificationError` unless a custom CA certificate is injected into Python's trust store.
    3. `curl -k` skips certificate validation (`--insecure`) and proves nothing about Python runtime TLS safety.
- **Impact:** Outbound calls to Meta API if unblocked; or application crashes with `SSLCertVerificationError` if DNS is naively poisoned without valid TLS.
- **Required Mitigation:**
  1. **Configurable Base URL:** Update `whatsapp/services.py` (upon implementation authorization) to read:
     ```python
     base_url = getattr(settings, "WHATSAPP_API_BASE_URL", "https://graph.facebook.com")
     url = f"{base_url}/{api_version}/{phone_id}/messages"
     ```
  2. In staging, set `WHATSAPP_API_BASE_URL = "http://mock-whatsapp:8080"` (plain HTTP to internal mock container, eliminating TLS issues cleanly).
  3. **Independent Network Denial:** Security group must deny outbound egress on TCP port 443 to Meta's public IP ranges (fail-closed).
- **Gating Precondition:** Python test script inside application container verifying `urllib.request.urlopen` reaches the mock container successfully with zero TLS exceptions.

---

### [R4] Database Concurrency Latency: Transaction/Row Locks vs. Sequence Contention
- **Severity:** Medium
- **Probability:** Medium
- **Technical Realignment on Sequence Contention:**
  - **Correction of Common Misconception:** In PostgreSQL 16, calling `nextval('ticket_no_seq')` does **NOT** hold transaction-level locks and does **NOT** wait for transaction commits. PostgreSQL sequences are non-transactional: `nextval()` obtains a momentary internal lock on the sequence memory buffer, advances the value, writes a WAL entry, and immediately releases the lock. It is virtually impossible for pure sequence generation to cause lock contention at 100 tickets/minute ($1.67\text{ req/s}$ sustained, with instantaneous peaks of $\sim 10\text{ req/s}$).
  - **True Source of Write Latency:** The actual risk of write latency and connection pool exhaustion comes from:
    1. **Row-level locks** on `clients_client` when updating `last_interaction_date` or checking previous agent assignments.
    2. **Synchronous post-save work** (e.g. email generation or synchronous signal handlers).
    3. **Long-running transactions** keeping PgBouncer backend connections busy.
  - **Throughput Sizing Reconciliation:**
    - 100 tickets/minute is an average throughput figure ($1.67\text{ tickets/s}$).
    - The 10 requests/second figure represents **instantaneous burst peak** (open arrival clusters or concurrent agent saves).
  - **Sequence Cache Warning:**
    - Do **NOT** adopt `CACHE 50` without measurement. In PostgreSQL with PgBouncer in transaction-pooling mode (50 backend connections), `CACHE 50` allocates sequence blocks *per connection*. This can cause sequence numbers to appear heavily out-of-order and introduces large sequence gaps if connections cycle.
    - Default `CACHE 1` easily handles hundreds of `nextval()` calls per second and should remain standard unless benchmarked on staging.
- **Required Mitigation:**
  1. Defer all notifications and post-save audits to background Celery tasks via `transaction.on_commit()`.
  2. Measure sequence acquisition latency on staging under Test 7; only evaluate sequence caching if `pg_stat_database` reveals sequence buffer bottlenecks.
- **Gating Precondition:** Verify average transaction duration on staging during Test 7 is $< 80\text{ ms}$.

---

### [R5] Non-Atomic Migration 0019 Lock Timeouts
- **Severity:** High
- **Probability:** Low
- **Technical Root Cause:**
  - Migration 0019 applies `ticket_no_seq` sequence creation and creates composite indexes (`CONCURRENTLY`).
  - PostgreSQL forbids `CREATE INDEX CONCURRENTLY` inside an atomic transaction block (`atomic = False` required).
  - If another transaction holds an `ACCESS EXCLUSIVE` or `SHARE UPDATE EXCLUSIVE` lock on `tickets_ticket`, the migration will block waiting for locks.
- **Impact:** Migration stalls, connection pool exhaustion, staging deployment failure.
- **Required Mitigation:**
  1. Set `atomic = False` in migration class.
  2. Set explicit `SET lock_timeout = '5s';` before concurrent DDL commands.
  3. Pause Celery workers and terminate idle application sessions before applying migration 0019.
- **Gating Precondition:** Dry-run migration 0019 on a staging database snapshot with active lock monitoring.

---

### [R6] Multi-Node Distributed k6 Identity Partitioning Bounds
- **Severity:** Medium
- **Probability:** Low (Controlled by hard runtime exception)
- **Technical Root Cause:**
  - The distributed agent allocation formula is:
    $$\text{effective\_vu} = (\text{NODE\_INDEX} \times \text{VUS\_PER\_NODE}) + \text{\_\_VU}$$
  - If a generator node runs more than 250 VUs with `VUS_PER_NODE=250`, Node 0's VU 251 collides with Node 1's VU 1 (`(1 \times 250) + 1 = 251`).
- **Impact:** Duplicate sessions, CSRF failures, contaminated performance metrics.
- **Required Mitigation:**
  - Master k6 script enforces `if (__VU > VUS_PER_NODE) throw new Error(...)`.
  - Multi-node topology rule:
    $$\text{Node Count} \ge \left\lceil \frac{\text{Target VUs}}{250} \right\rceil$$
    - Test 4 (250 VUs): 1 Node
    - Test 5 (500 VUs): 2 Nodes
    - Test 6 (1,000 VUs): 4 Nodes
- **Gating Precondition:** Verify k6 distributed orchestrator configuration sets matching `NODE_INDEX` and limits `vus <= 250` per node.

---

### [R7] Memory Fragmentation & Worker Drift During 8-Hour Soak Test (Test 8)
- **Severity:** Medium
- **Probability:** Medium
- **Technical Root Cause:**
  - Under 8 hours of continuous ORM operations, Python's memory allocator (glibc `malloc`) can suffer heap fragmentation.
  - Long-running Gunicorn workers may experience gradual RSS growth.
- **Impact:** Worker OOM restarts, transient 502 Bad Gateway responses during worker recycling.
- **Required Mitigation:**
  1. Configure Gunicorn `--max-requests 10000 --max-requests-jitter 1000` to recycle workers gracefully before fragmentation causes OOM.
  2. Configure container memory limit to 4GB with Prometheus alerts on memory slope $> 25\%$.
- **Gating Precondition:** Monitor worker memory stability during Hour 1 of Test 8 before continuing full 8-hour run.

---

### [R8] Private S3 Storage Presigned URL Latency
- **Severity:** Medium
- **Probability:** Low
- **Technical Root Cause:**
  - Generating S3 presigned URLs requires cryptographic signing (HMAC-SHA256 with AWS STS credentials).
  - If AWS IAM credential refresh or cross-region latency occurs, document view endpoints could suffer latency spikes.
- **Impact:** Slow document preview response times in React frontend.
- **Required Mitigation:**
  1. Use S3 regional endpoints (`s3.us-east-1.amazonaws.com`).
  2. Cache presigned download URLs in Redis with a 15-minute TTL.
- **Gating Precondition:** Verify presigned URL generation latency $< 15\text{ ms}$ on staging.

---

## 4. Teardown Rehearsal Protocol (Status: NOT EXECUTED)

The teardown rehearsal on a disposable staging database is **EXPLICITLY NOT EXECUTED**. It must be executed as a gating condition prior to any staging teardown.

### Exact Rehearsal & Verification Procedure:
1. **Pre-Rehearsal Baseline Capture:**
   Record exact row counts for all non-synthetic tables:
   ```sql
   SELECT 
       (SELECT COUNT(*) FROM clients_client WHERE client_id NOT LIKE 'CL-S%') AS real_clients,
       (SELECT COUNT(*) FROM policies_policy WHERE policy_number NOT LIKE 'POL-S%') AS real_policies,
       (SELECT COUNT(*) FROM tickets_ticket WHERE ticket_no NOT LIKE 'INS-S%') AS real_tickets,
       (SELECT COUNT(*) FROM users_user WHERE username NOT LIKE 'agent\_load\_%' ESCAPE '\') AS real_users;
   ```
2. **Controlled Synthetic Seed:**
   Execute `seed_synthetic_data.py` with `SYNTH_RUN_ID = "SRUN_REHEARSAL_001"` on the disposable database (5,000 clients, 10,000 policies, 1,000 tickets).
3. **Dry-Run Inspection:**
   Execute `teardown_synthetic_data.py --synth-run-id SRUN_REHEARSAL_001`.
   Assert that reported synthetic counts match the seeded run and preserved counts match the baseline.
4. **Live Purge:**
   Execute `teardown_synthetic_data.py --commit --synth-run-id SRUN_REHEARSAL_001`.
5. **Post-Purge Mathematical Verification:**
   Assert that non-synthetic row counts match the pre-rehearsal baseline **to the exact row** ($\Delta = 0$).
   Assert that zero orphan records exist across child tables.

---

## 5. Staging Gating Authorization Summary

```
┌────────────────────────────────────────────────────────────────────────┐
│             STAGING REHEARSAL AUTHORIZATION GATING GATES               │
└────────────────────────────────────────────────────────────────────────┘

[ ] GATE 1: RATE-LIMIT SETTINGS MAPPING
    [ ] settings.py explicitly maps RATELIMIT_ENABLE = _env_bool("DJANGO_RATELIMIT_ENABLE", default=True).

[ ] GATE 2: WHATSAPP MOCK ROUTING & EGRESS DENIAL
    [ ] settings.py supports WHATSAPP_API_BASE_URL.
    [ ] Security group blocks outbound port 443 to Meta IP ranges.
    [ ] In-cluster HTTP mock container verified reachable without TLS errors.

[ ] GATE 3: OUTBOUND EMAIL QUARANTINE
    [ ] EMAIL_BACKEND set to locmem/mailpit. Outbound TCP 25/465/587 blocked.

[ ] GATE 4: DISPOSABLE DATABASE TEARDOWN REHEARSAL
    [ ] Completed on disposable database with verified Delta = 0 on baseline records.

[ ] GATE 5: MULTI-NODE k6 TOPOLOGY
    [ ] Generator instances configured with max 250 VUs per node.
```
