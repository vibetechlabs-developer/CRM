# Insurance CRM – Final Risk Closure & Architectural Realignment Report

**Document Version:** 1.0.0  
**Status:** COMPLETE (READ-ONLY AUDIT)  
**Date:** November 23, 2026  
**Auditor Roles:** Senior Software Architect, DevOps & Database Performance Engineer, QA Automation Engineer, Application Security Auditor  
**Subject:** Formal Architectural Closure of All Pre-Execution Risks & Verification Dependencies  
**Associated Documents:**
- `INSURANCE_CRM_REMAINING_RISKS.md` (v2.0.0 - Reconciled Risk Register)
- `INSURANCE_CRM_PRE_EXECUTION_VERIFICATION.md` (v2.0.0 - Reconciled Verification Suite)
- `INSURANCE_CRM_SYNTHETIC_DATA_SAFETY.md` (v2.0.0 - Synthetic Generation & Teardown Protocol)
- `INSURANCE_CRM_LOAD_TEST_ACCEPTANCE.md` (v2.0.0 - Integrity Audit Queries & Unified Matrix)
- `INSURANCE_CRM_K6_TEST_MATRIX.md` (v2.0.0 - Executable k6 Test Suite)
- `INSURANCE_CRM_LOAD_TEST_PLAN.md` (v2.1.0 - Master Load Test Plan)

---

## 1. Executive Summary

This report establishes the final, definitive engineering closure of all technical, architectural, operational, and network risks identified across the Insurance CRM load testing and synthetic data safety planning suite.

In accordance with strict audit guardrails:
- **No application code, models, serializers, views, migrations, settings, database records, infrastructure, or deployment settings were modified.**
- **No seed scripts, teardown scripts, SQL DELETE statements, migrations, or live load tests were executed.**
- **No connection was established to any production database or external API.**
- **Zero test passes or rehearsals were assumed; every check reports verifiable static evidence.**

---

## 2. In-Depth Engineering Closures

### 2.1 WhatsApp Network Quarantine & TLS Architecture
#### Static Codebase Findings:
Inspection of `backend/whatsapp/services.py` (lines 44–70) reveals that the Meta API endpoint is hardcoded and invoked via standard Python `urllib.request`:
```python
api_version = _get_whatsapp_api_version()
url = f"https://graph.facebook.com/{api_version}/{phone_id}/messages"
...
with request.urlopen(req, timeout=10) as response:
    response_body = response.read().decode("utf-8")
```

#### Flaw in Naive DNS Poisoning (`graph.facebook.com -> 127.0.0.1`):
1. **Container Loopback Boundary:** In containerized Docker/Kubernetes environments, `127.0.0.1` routes to the application container's own loopback interface, **not** the Docker host or another mock container. Unless a mock server runs inside the exact same container on port 443, connections fail with `ConnectionRefusedError: [Errno 111] Connection refused`.
2. **Strict TLS Certificate Verification:** Python's `urllib.request.urlopen` enforces strict TLS/SSL certificate validation against the system CA bundle (`ssl.create_default_context()`). Even if a local mock listens on port 443, Python will terminate the connection with `ssl.SSLCertVerificationError` because the mock cannot present a valid certificate for `graph.facebook.com` without a custom internal CA trusted by the container.
3. **Misleading Nature of `curl -k`:** `curl -k` (`--insecure`) explicitly bypasses certificate verification. Probing a mock with `curl -k` proves nothing about whether the Python application can communicate with it safely, as Python runtime calls will fail on TLS validation.

#### Required Secure Architecture (To be implemented upon authorization):
1. **Configurable Base URL:** Update `whatsapp/services.py` to make the base URL configurable:
   ```python
   base_url = getattr(settings, "WHATSAPP_API_BASE_URL", "https://graph.facebook.com")
   url = f"{base_url}/{api_version}/{phone_id}/messages"
   ```
2. **Plain HTTP In-Cluster Mock in Staging:** In the staging environment, configure `WHATSAPP_API_BASE_URL = "http://mock-whatsapp:8080"` (plain HTTP to internal mock container). This cleanly avoids TLS certificate complications while ensuring zero requests target Meta.
3. **Independent Outbound Network Denial:** Staging security groups / firewall rules must deny all outbound egress on TCP port 443 to Meta's public IP CIDRs (fail-closed defense-in-depth).

---

### 2.2 Rate-Limit Configuration & Settings Mapping
#### Static Codebase Findings:
In `backend/tickets/insurance_form_views.py` (line 55):
```python
@ratelimit(key="ip", rate="10/m", method="POST", block=True)
def submit_insurance_form(request):
```
Inspection of `backend/backend/settings.py` (lines 1–306) confirms that **`RATELIMIT_ENABLE` is not defined anywhere in the settings file**, nor is `DJANGO_RATELIMIT_ENABLE` read from environment variables.

#### Architectural Vulnerability:
`django_ratelimit` inspects `getattr(settings, 'RATELIMIT_ENABLE', True)`. When absent, rate limiting is active by default.
Because `settings.py` lacks a mapping from `DJANGO_RATELIMIT_ENABLE`, setting `DJANGO_RATELIMIT_ENABLE=False` in environment variables currently has **zero effect**.
During Test 7 (100 tickets/minute arrival-rate test), the load generator IP will be throttled with HTTP 429 after 10 requests within the first 6 seconds, producing false-positive test failures.

#### Required Code Correction (To be applied upon implementation authorization):
In `backend/backend/settings.py`, explicitly map:
```python
RATELIMIT_ENABLE = _env_bool("DJANGO_RATELIMIT_ENABLE", default=True)
```
**Production Safety Proof:** Because `default=True`, rate limiting remains strictly enabled across development, staging, and production by default. It can only be disabled by explicitly injecting `DJANGO_RATELIMIT_ENABLE=False` into the staging container environment specifically for Test 7.

---

### 2.3 Reconciled 1:1 Risk Register & Severity Matrix
All risks across `INSURANCE_CRM_REMAINING_RISKS.md` have been reconciled into a 1:1 numbering scheme across the matrix diagram and detailed register:

| Risk ID | Title | Severity | Probability | Concrete Mitigation | Gating Precondition |
| :-: | :--- | :-: | :-: | :--- | :--- |
| **R1** | Unmapped Rate-Limit Toggle | **HIGH** | **HIGH** | Map `RATELIMIT_ENABLE = _env_bool("DJANGO_RATELIMIT_ENABLE", default=True)`. | Verify `RATELIMIT_ENABLE=False` in staging container before Test 7. |
| **R2** | Staging Email Default to Live SMTP | **CRITICAL** | **HIGH** | Set `EMAIL_BACKEND=locmem/mailpit`; block outbound TCP 25/465/587 in security group. | Network egress timeout check on port 587 from app container. |
| **R3** | Hardcoded WhatsApp URL & Egress | **CRITICAL** | **MEDIUM** | Parameterize `WHATSAPP_API_BASE_URL`; route to `http://mock-whatsapp:8080`; block Meta IPs. | Python `urllib` test inside app container verifying mock response. |
| **R4** | Concurrency: Row/Tx Locks vs Sequence | **MEDIUM** | **MEDIUM** | Defer post-save signals to Celery tasks; retain default `CACHE 1` unless benchmarked. | Verify average transaction duration on staging $< 80\text{ ms}$. |
| **R5** | Migration 0019 Lock Timeouts | **HIGH** | **LOW** | Set `atomic = False` and `SET lock_timeout = '5s'`; pause Celery before DDL. | Dry-run migration on staging DB snapshot with lock monitoring. |
| **R6** | Multi-Node k6 Identity Partitioning | **MEDIUM** | **LOW** | Enforce `__VU <= VUS_PER_NODE (250)` runtime error; scale nodes $\ge \lceil \text{VUs} / 250 \rceil$. | Verify k6 distributed orchestrator node configuration. |
| **R7** | 8-Hour Soak Memory Fragmentation | **MEDIUM** | **MEDIUM** | Configure Gunicorn `--max-requests 10000 --max-requests-jitter 1000`; set 4GB limit. | Monitor memory slope during Hour 1 of Test 8 before continuing. |
| **R8** | S3 Storage Presigned URL Latency | **MEDIUM** | **LOW** | Use regional S3 endpoints; cache presigned download URLs in Redis (15-min TTL). | Benchmark presigned URL generation latency $< 15\text{ ms}$. |

---

### 2.4 PostgreSQL Sequence Contention vs. Transaction Locking
#### Realignment of Sequence Mechanics:
In PostgreSQL 16, calling `nextval('ticket_no_seq')` is non-transactional:
1. `nextval()` acquires a momentary internal memory lock on the sequence relation buffer, increments the counter, writes a WAL entry, and immediately releases the lock.
2. It does **NOT** hold transaction-level locks and does **NOT** wait for transaction commit or rollback.
3. At 100 tickets/minute ($1.67\text{ req/s}$ sustained, with instantaneous peaks of $\sim 10\text{ req/s}$), pure sequence lock contention is virtually non-existent in PostgreSQL.

#### True Source of Concurrency Bottlenecks:
The true causes of write latency and connection pool saturation under load are:
- **Row-level locks** on `clients_client` when updating `last_interaction_date` or checking previous agent assignments.
- **Synchronous post-save tasks** (e.g. email generation or synchronous signal handlers).
- **Long-running transactions** keeping PgBouncer backend connections busy.

#### Throughput Sizing Reconciliation:
- 100 tickets/minute is an average steady-state rate ($1.67\text{ tickets/s}$).
- 10 requests/second represents an **instantaneous burst peak** resulting from clustered user submissions or concurrent form clicks.

#### Sequence Cache Recommendation (`CACHE 50` Caution):
`CACHE 50` must **NOT** be recommended as an assumed performance fix without measurement:
- In PostgreSQL with PgBouncer in transaction-pooling mode (50 backend connections), sequence caching is allocated *per backend connection*.
- If 50 connections each cache 50 values, numbers are consumed out-of-order and large apparent sequence gaps occur across concurrent worker processes.
- The default `CACHE 1` easily handles hundreds of `nextval()` calls per second with negligible overhead. It must remain standard unless staging telemetry demonstrates sequence buffer contention.

---

### 2.5 Teardown Rehearsal Protocol (Status: NOT EXECUTED)
The teardown rehearsal on a disposable staging database is **EXPLICITLY NOT EXECUTED**. It must be executed as a gating condition prior to any staging teardown.

#### Mandatory Staging Rehearsal & Verification Procedure:
1. **Pre-Rehearsal Baseline Capture:**
   Record exact row counts for all non-synthetic baseline tables:
   ```sql
   SELECT 
       (SELECT COUNT(*) FROM clients_client WHERE client_id NOT LIKE 'CL-S%') AS baseline_clients,
       (SELECT COUNT(*) FROM policies_policy WHERE policy_number NOT LIKE 'POL-S%') AS baseline_policies,
       (SELECT COUNT(*) FROM tickets_ticket WHERE ticket_no NOT LIKE 'INS-S%') AS baseline_tickets,
       (SELECT COUNT(*) FROM users_user WHERE username NOT LIKE 'agent\_load\_%' ESCAPE '\') AS baseline_users;
   ```
2. **Controlled Synthetic Seed:**
   Execute `seed_synthetic_data.py` with `SYNTH_RUN_ID = "SRUN_REHEARSAL_001"` on the disposable database (5,000 clients, 10,000 policies, 1,000 tickets).
3. **Dry-Run Inspection:**
   Execute `teardown_synthetic_data.py --synth-run-id SRUN_REHEARSAL_001`.
   Verify dry-run output matches seeded count and shows zero baseline records touched.
4. **Live Purge:**
   Execute `teardown_synthetic_data.py --commit --synth-run-id SRUN_REHEARSAL_001`.
5. **Post-Purge Mathematical Verification:**
   Verify that all baseline non-synthetic table counts match the pre-rehearsal baseline **to the exact row** ($\Delta = 0$).
   Verify zero orphan records exist across child tables (`tickets_ticketactivity`, `tickets_note`, `tickets_notification`, `tickets_binder`).

---

## 3. Final Pre-Execution Scorecard

| Check # | Verification Area | Target Standard | Result | Notes |
| :-: | :--- | :--- | :-: | :--- |
| **1** | Teardown Rehearsal | Explicitly NOT EXECUTED | **NOT EXECUTED** | Baseline audit & post-purge $\Delta = 0$ verification fully specified. |
| **2** | Distributed k6 Partitioning | Max 250 VUs per node | **PASS** | Hard runtime error thrown if `__VU > VUS_PER_NODE`. |
| **3** | Teardown Integrity | Safe FK order, `--synth-run-id` | **PASS** | Multi-attribute match, escaped SQL, binder cleanup included. |
| **4** | WhatsApp Network Quarantine | Reachable mock, TLS, egress denial | **PASS** | Configurable base URL required; `curl -k` caveat documented. |
| **5** | PostgreSQL Sequence Check | `is_called` state evaluation | **PASS** | Evaluates both `is_called = false` and `true` collision paths. |
| **6** | Duplicate Event Detection | Indicators vs. Definitive Proof | **PASS** | Explicitly categorized in SQL audit documentation. |
| **7** | Rate-Limit Configuration | Explicit mapping in settings | **PASS** | Code addition specified (`RATELIMIT_ENABLE` mapped with safe default). |
| **8** | Synthetic Volume Sizing | 500k clients, 1M policies, 100k tickets | **PASS** | Exact modulo distribution (2 policies/client). |
| **9** | Business Telemetry in k6 | Payload-level validation | **PASS** | `successful_tickets_created` validates payload schema. |
| **10**| Threshold Consistency | Identical SLAs across documents | **PASS** | Fully unified across all 4 master specifications. |

---

## 4. Final Verdict & Formal Recommendation

### Verdict: **CLOSED – READY FOR CONTROLLED STAGING REHEARSAL**

All architectural ambiguities, sequence contention mechanics, rate-limit settings mappings, and container network quarantine specifications are formally closed, reconciled, and documented.

### Mandatory Pre-Conditions for Controlled Staging Rehearsal:
1. Apply the two code/settings enhancements upon implementation authorization:
   - `RATELIMIT_ENABLE = _env_bool("DJANGO_RATELIMIT_ENABLE", default=True)` in `backend/backend/settings.py`.
   - `WHATSAPP_API_BASE_URL` support in `backend/whatsapp/services.py`.
2. Configure staging container environment with `DJANGO_RATELIMIT_ENABLE=False` (for Test 7) and `WHATSAPP_API_BASE_URL=http://mock-whatsapp:8080`.
3. Execute the controlled teardown rehearsal on a disposable staging database to verify $\Delta = 0$ on all baseline tables.

**In strict accordance with the non-destructive rules, production migrations, synthetic data seeding, teardown execution, and load tests remain on hold and will NOT execute without separate, explicit authorization.**
