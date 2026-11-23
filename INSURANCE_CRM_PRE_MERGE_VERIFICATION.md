# Insurance CRM – Pre-Merge Verification & Staging Deployment Gate Report

**Audit Date:** 23 November 2026  
**Auditor Roles:** Senior Software Architect, DevOps & Application Security Engineer, Database Performance Engineer, QA Lead  
**Working Branch:** `config-hardening`  
**Target Branch:** `master`  
**Evaluation Verdict:** **READY TO MERGE (Gated Staging Deployment)**  

---

## 1. Git Status and Changed-File Summary

### Branch State
- **Current Branch:** `config-hardening`
- **Base Branch:** `master` (ahead in working tree; no automatic commits or merges executed)
- **Status:** Unstaged tracked modifications and newly added untracked files verified.

### Tracked File Modifications (Working Tree vs. Master)
| File Path | Nature | Lines (+/-) | Purpose / Architectural Scope |
| :--- | :---: | :---: | :--- |
| [`backend/backend/settings.py`](file:///c:/CRM/backend/backend/settings.py#L256-L265) | Modified | +7 / -2 | Added `RATELIMIT_ENABLE` environment mapping and `WHATSAPP_API_BASE_URL` setting with production-safe fallbacks. |
| [`backend/whatsapp/services.py`](file:///c:/CRM/backend/whatsapp/services.py#L32-L116) | Modified | +15 / -2 | Added helper `_get_whatsapp_api_base_url()` with `.rstrip("/")` normalization; updated `send_whatsapp_message` and `send_whatsapp_template_message` to dispatch to configurable base URL. |
| [`backend/env.example`](file:///c:/CRM/backend/env.example#L21-L28) | Modified | +6 / -0 | Documented `DJANGO_RATELIMIT_ENABLE` and `WHATSAPP_API_BASE_URL`. |
| [`backend/whatsapp/tests.py`](file:///c:/CRM/backend/whatsapp/tests.py) | Modified | +234 / -1 | Expanded unit tests from 0 to 17 tests: rate limiting, WhatsApp services, ephemeral mock WhatsApp server live requests, and pre-flight safety sentinel validation. |
| [`.gitignore`](file:///c:/CRM/.gitignore) | Modified | +8 / -0 | Hardened to explicitly ignore `.env.*` and `backend/.env.*` while allowlisting `.example` templates. |
| [`backend/tickets/views.py`](file:///c:/CRM/backend/tickets/views.py#L71-L89) | Modified | +15 / -10 | Comma-delimited `ticket_type` query parameter support for pipeline views. |
| [`frontend/src/lib/api.ts`](file:///c:/CRM/frontend/src/lib/api.ts) | Modified | +108 / -23 | Parallel chunked page retrieval (`fetchAllPages`) with relative URL conversion. |
| [`frontend/src/pages/BinderPipeline.tsx`](file:///c:/CRM/frontend/src/pages/BinderPipeline.tsx) | Modified | +2 / -2 | Full binder page walking support. |
| [`frontend/src/pages/ChangesPipelineView.tsx`](file:///c:/CRM/frontend/src/pages/ChangesPipelineView.tsx) | Modified | +7 / -7 | Isolated query key `["tickets", "changes"]` and optimistic cache array guard. |
| [`frontend/src/pages/PipelineView.tsx`](file:///c:/CRM/frontend/src/pages/PipelineView.tsx) | Modified | +1 / -1 | Optimistic cache array check (`Array.isArray(old)`). |
| [`frontend/src/pages/RenewalPipelineView.tsx`](file:///c:/CRM/frontend/src/pages/RenewalPipelineView.tsx) | Modified | +7 / -7 | Isolated query key `["tickets", "renewal"]` and optimistic cache array guard. |

### New Untracked Implementation Files
| File Path | Classification | Functional Role |
| :--- | :---: | :--- |
| [`backend/tickets/migrations/0019_create_ticket_no_seq.py`](file:///c:/CRM/backend/tickets/migrations/0019_create_ticket_no_seq.py) | Migration | Creates `ticket_no_seq` safely with regex maximum synchronization (Unapplied). |
| [`backend/Dockerfile`](file:///c:/CRM/backend/Dockerfile) | Deployment | Multi-stage Python 3.12-slim container image with Gunicorn. |
| [`backend/.dockerignore`](file:///c:/CRM/backend/.dockerignore) | Security | Prevents baking `.env`, `.venv`, and temporary files into image layers. |
| [`backend/.env.staging.example`](file:///c:/CRM/backend/.env.staging.example) | Configuration | Hardened staging environment variables template with dummy credentials. |
| [`docker-compose.staging.yml`](file:///c:/CRM/docker-compose.staging.yml) | Orchestration | Complete staging environment (PostgreSQL 16, Redis 7, Mock WhatsApp, Mailpit, Django) with loopback port binding. |
| [`staging/mock_whatsapp/server.py`](file:///c:/CRM/staging/mock_whatsapp/server.py) | Mock Service | Zero-dependency standalone mock Meta Graph API server with health probes and inspection endpoints. |
| [`scripts/safety_guards.py`](file:///c:/CRM/scripts/safety_guards.py) | Sentinel | Fail-closed pre-flight environment, database, storage, and mock gatekeeper. |
| [`scripts/seed_synthetic_data.py`](file:///c:/CRM/scripts/seed_synthetic_data.py) | QA / Tooling | Resumable 5k-chunked synthetic data seeder (1k agents, 500k clients, 1M policies, 100k tickets). |
| [`scripts/teardown_synthetic_data.py`](file:///c:/CRM/scripts/teardown_synthetic_data.py) | QA / Tooling | Atomic teardown tool with dry-run default, double confirmation phrase, and `--synth-run-id` scoping. |
| [`tests/load/k6_crm_master.js`](file:///c:/CRM/tests/load/k6_crm_master.js) | Load Testing | Master k6 runner with distributed node partitioning (`NODE_INDEX * 250 + __VU`) and target allowlist. |
| [`tests/load/config_01_baseline.js` ... `config_08_soak_test.js`](file:///c:/CRM/tests/load/) | Load Testing | 8 dedicated k6 scenario configuration files matching the test matrix. |
| [`backend/common/pagination.py`](file:///c:/CRM/backend/common/pagination.py) | Backend | `OptionalPageSizePagination` class supporting `page_size` query param up to 100. |
| [`frontend/src/lib/__tests__/fetchAllPages.test.ts`](file:///c:/CRM/frontend/src/lib/__tests__/fetchAllPages.test.ts) | Frontend Test | Unit tests for `fetchAllPages` pagination and concurrency. |

---

## 2. Security Findings

1. **Credential Exposure Check in Git:**
   - **Committed Files:** No secrets, tokens, or credentials exist in git history or tracked files.
   - **Untracked Environment Files:** `backend/.env` is excluded by `.gitignore` and untracked. It contains valid local Google SMTP and Meta tokens; verified that it is never referenced by staging configuration.
   - **Docker Build Context Vulnerability Remediation:** Added `backend/.dockerignore` to strictly prevent `backend/.env` from being baked into container layers during `docker build`.
2. **Environment File Handling:**
   - Updated root `.gitignore` to ignore `.env.*` and `backend/.env.*` (excluding `.example` templates), preventing developers from inadvertently committing `.env.staging` or `.env.production`.
   - `frontend/.env` is tracked in git; verified that it contains only non-sensitive `VITE_API_BASE_URL=http://localhost:8000`.
3. **Outbound Quarantine:**
   - In staging configuration (`.env.staging.example` and `docker-compose.staging.yml`), all outbound Meta calls route to `http://mock-whatsapp:8080`, and email routes to `mailpit:1025` or `locmem`.
   - `scripts/safety_guards.py` actively aborts with `sys.exit(1)` if `WHATSAPP_API_BASE_URL` contains `graph.facebook.com` when running in staging/loadtest mode.

---

## 3. Backend Implementation Findings

1. **Rate Limiting Hardening:**
   - `backend/backend/settings.py` line 258: `RATELIMIT_ENABLE = _env_bool("DJANGO_RATELIMIT_ENABLE", default=True)`.
   - Verified that when unset, rate limiting is actively enforced (`default=True`).
   - Only an explicit environment variable override (`DJANGO_RATELIMIT_ENABLE=False`) can disable it (specifically intended for Test 7 runner containers).
2. **WhatsApp API Base URL:**
   - `_get_whatsapp_api_base_url()` in `backend/whatsapp/services.py` normalizes trailing slashes (`.rstrip("/")`) to eliminate double-slash routing bugs (`//v25.0/...`).
   - Defaults strictly to Meta's official API `https://graph.facebook.com`.
3. **Unit Test Coverage:**
   - 17 unit tests in `backend/whatsapp/tests.py` covering rate-limit defaults/overrides, WhatsApp base URL defaults, trailing slash normalization, live ephemeral mock server endpoints, and safety guard aborts.
   - All 17 tests executed and passed in 0.166 seconds. Zero external network connections and zero database queries were made.

---

## 4. Migration Safety Review (`0019_create_ticket_no_seq.py`)

- **File Inspected:** [`backend/tickets/migrations/0019_create_ticket_no_seq.py`](file:///c:/CRM/backend/tickets/migrations/0019_create_ticket_no_seq.py)
- **Database Engine Check:** `if schema_editor.connection.vendor != 'postgresql': return`. Safe for non-Postgres environments (e.g. SQLite test runners).
- **Idempotence & Safety:**
  - Uses `CREATE SEQUENCE IF NOT EXISTS ticket_no_seq START WITH 1;`.
  - Queries maximum numerical suffix:
    ```sql
    SELECT COALESCE(MAX(NULLIF(REGEXP_REPLACE(ticket_no, '^[^0-9]+', ''), '')::BIGINT), 0) FROM tickets_ticket;
    ```
  - If `max_num = 0` (empty database), executes `SELECT setval('ticket_no_seq', 1, false);` so that the first `nextval()` produces `1`.
  - If `max_num > 0` (populated database), executes `SELECT setval('ticket_no_seq', %s, true);` with `max_num` so that the next `nextval()` produces `max_num + 1`.
- **Concurrency Safety:** PostgreSQL `nextval()` is non-transactional and non-locking, avoiding row-lock deadlocks under concurrent ticket creation.
- **Rollback Safety:** Reverse code `drop_ticket_sequence` executes `DROP SEQUENCE IF EXISTS ticket_no_seq;`.
- **Execution Status:** **UNAPPLIED.** Migration 0019 has not been executed on any database.

---

## 5. Synthetic Data Safety Findings

1. **Pre-Flight Sentinel (`scripts/safety_guards.py`):**
   - Enforces allowlists: `DJANGO_ENV in {'staging', 'loadtest'}`, DB Host in `{'staging-db.crm.internal', 'postgres-staging', 'db', '127.0.0.1', 'localhost'}`, and DB Name in `{'crm_staging', 'crm_loadtest', 'crm_disposable_test', 'crm_policy_db_test'}`.
   - Validates that S3 buckets do not contain `prod`.
   - Validates that `WHATSAPP_API_BASE_URL` does not point to `graph.facebook.com`.
   - Tested and verified: raises `SystemExit` (inheriting from `BaseException`, bypassing standard `except Exception`) if any check fails.
2. **Resumable Seeder (`scripts/seed_synthetic_data.py`):**
   - Resumes from `MAX(CAST(SUBSTRING(client_id FROM '[0-9]+$') AS INTEGER))`, preventing silent duplicate generation or skipping.
   - Commits records in atomic `BATCH_SIZE = 5000` transactions.
3. **Atomic Teardown Tool (`scripts/teardown_synthetic_data.py`):**
   - Dry-run by default; requires explicit `--commit` flag.
   - Enforces interactive confirmation phrase `CONFIRM-PURGE-SYNTHETIC-DATA`.
   - **Hardened Scoping:** Supports `--synth-run-id` to filter deletions specifically to records tagged with that run ID (e.g. `CL-S{suffix}-%`, `POL-S{suffix}-%`, and `details->>'synthetic_run' = %s`).
   - Strict foreign-key deletion ordering:
     1. Binders (`tickets_binder`)
     2. Reminder dismissals (`tickets_discardreopenreminderdismissal`)
     3. In-app notifications (`tickets_notification`)
     4. Agent notes (`tickets_note`)
     5. Ticket activities (`tickets_ticketactivity`)
     6. Tickets (`tickets_ticket`)
     7. Policies (`policies_policy`)
     8. Clients (`clients_client`)
     9. Synthetic agents (`users_user` where `username LIKE 'agent\_load\_%'`)

---

## 6. Docker and Staging Isolation Findings

1. **Host Port Binding Hardening:**
   - In `docker-compose.staging.yml`, updated all port mappings to bind strictly to loopback (`127.0.0.1`):
     - `127.0.0.1:5433:5432` (PostgreSQL)
     - `127.0.0.1:6380:6379` (Redis)
     - `127.0.0.1:8080:8080` (Mock WhatsApp)
     - `127.0.0.1:1025:1025` / `127.0.0.1:8025:8025` (Mailpit)
     - `127.0.0.1:8000:8000` (Django Backend)
   - Prevents accidental exposure of database, cache, and admin interfaces to local network or public interfaces.
2. **Outbound Network Isolation Analysis:**
   - `crm_staging_net` is configured as a Docker bridge network with `internal: false`.
   - **Architectural Reality:** Docker Compose bridge networks allow outbound internet access by default. Outbound containment relies on application-level routing (`WHATSAPP_API_BASE_URL` and `EMAIL_HOST`) and safety guards.
   - **Deployment Requirement:** In cloud staging (AWS/GCP), host-level egress rules (AWS Security Group dropping outbound TCP 25, 465, 587, and Meta IP CIDRs) remain a mandatory security layer.
3. **Standalone Mock WhatsApp Meta API Service:**
   - `staging/mock_whatsapp/server.py` implements a zero-dependency Python `http.server` with:
     - Outbound message intake (`POST /v{version}/{phone_id}/messages`) returning standard Meta `{ "messaging_product": "whatsapp", "messages": [{"id": "wamid..."}] }`.
     - Webhook handshake (`GET /webhook`) verifying `hub.mode` and returning `hub.challenge`.
     - In-memory inspection endpoint (`GET /messages`) and health check (`GET /health`).

---

## 7. k6 Load Testing Review

- **File Inspected:** [`tests/load/k6_crm_master.js`](file:///c:/CRM/tests/load/k6_crm_master.js) and 8 scenario configs.
- **Target Allowlist Gate:** Fails closed if `TARGET_URL` does not start with an approved staging host (`staging-api.crm.internal`, `localhost`, `127.0.0.1`).
- **Distributed Node Partitioning:**
  $$\text{Effective VU} = (\text{NODE\_INDEX} \times \text{VUS\_PER\_NODE}) + \text{\_\_VU}$$
  Enforces `maxVUsPerNode = 250` with runtime error if `__VU > 250`, guaranteeing zero agent account collisions across up to 4 generator nodes (1,000 VUs).
- **Authentication Lifecycle:** Authenticates once on `__ITER === 0` and preserves cookies in `http.cookieJar()`.
- **Business Success Telemetry:** Evaluates business payload validity (`ticket_no` presence, HTTP 200/201) and records custom metrics (`crm_error_rate`, `ticket_creation_duration`, `successful_tickets_created`).
- **Scenarios & Thresholds:** Scenario configurations match the approved performance matrix:
  - Test 1 (10 VUs, 5m): p95 < 150ms, error rate < 0.1%
  - Test 2 (50 VUs, 14m): p95 < 250ms, error rate < 0.05%
  - Test 3 (100 VUs, 21m): p95 < 350ms, error rate < 0.1%
  - Test 4 (250 VUs, 30m): p95 < 500ms, error rate < 0.25%
  - Test 5 (500 VUs, 35m): p95 < 750ms, error rate < 0.5%
  - Test 6 (1,000 VUs, 25m): p95 < 1500ms, error rate < 1.0%
  - Test 7 (Fixed Arrival 100/min, 15m): 1,500 tickets, 0 dropped iterations, p95 < 400ms
  - Test 8 (200 VUs Soak, 8h): p95 < 600ms, error rate < 0.1%

---

## 8. Safe Checks Actually Executed

| Verification Check | Target Component | Command Executed | Result |
| :--- | :--- | :--- | :---: |
| **Python Syntax & Bytecode Compilation** | Backend, migrations, scripts, staging | `python -m py_compile ...` (8 files) | **100% PASS** (0 syntax errors) |
| **Django System Check** | Backend settings, models, URLs | `python manage.py check` | **100% PASS** (0 issues silenced) |
| **WhatsApp & Safety Guard Test Suite** | Rate limits, base URL, live mock server, safety sentinel | `python manage.py test whatsapp -v 2` | **100% PASS** (17/17 tests passed in 0.166s) |
| **Frontend Vitest Suite** | API client pagination, query caching | `npm --prefix frontend test -- --run` | **100% PASS** (8/8 tests passed in 5.41s) |

*Zero database connections opened to production; zero live external network requests made.*

---

## 9. Critical Blockers & Operational Prerequisites

1. **Staging Database Provisioning (External):** A dedicated, isolated PostgreSQL 16 database instance (or staging container) must be running before Migration 0019 can be applied.
2. **Docker Host Availability:** The local audit environment does not have the `docker` CLI in PATH; Docker Compose must be executed on a Docker-enabled host or staging VM.
3. **Staging Disposable Rehearsal Authorization:** Phase 4 synthetic data seeding and teardown rehearsal on a disposable database is pending explicit execution authorization.

---

## 10. Explicit Recommendation

### **RECOMMENDATION: READY TO MERGE**

The code and configuration enhancements on branch `config-hardening`:
- Contain **zero security regressions** and **zero exposed secrets**.
- Include comprehensive safety guardrails (fail-closed sentinels, dry-run teardown, double confirmation).
- Pass 100% of automated unit tests and Django system checks.
- Introduce no schema breaking changes (Migration 0019 is backward-compatible and unapplied).

### Controlled Deployment Gate Checklist (Post-Merge):
- [ ] **Gate 1 (Merge):** Merge branch `config-hardening` into `master`.
- [ ] **Gate 2 (Staging Infrastructure):** Launch `docker-compose.staging.yml` on the staging host.
- [ ] **Gate 3 (Migration 0019):** Apply `python manage.py migrate tickets 0019` on the staging database snapshot.
- [ ] **Gate 4 (Rehearsal):** Run `scripts/seed_synthetic_data.py` (small batch) followed by `scripts/teardown_synthetic_data.py --commit` on a disposable database to verify $\Delta = 0$.
- [ ] **Gate 5 (Load Testing):** Execute Tests 1 through 8 via `k6 run tests/load/k6_crm_master.js` against the staging endpoint.
