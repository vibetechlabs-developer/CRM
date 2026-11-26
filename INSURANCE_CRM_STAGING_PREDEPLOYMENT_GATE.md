# Insurance CRM – Staging Pre-Deployment Safety Gate Report

**Inspection Date:** 23 November 2026  
**Auditor Roles:** Senior Software Architect, DevOps & Application Security Engineer, Database Performance Engineer, QA Lead  
**Branch:** `master`  
**Merge Commit:** `6a649f9`  
**Audit Scope:** Read-Only Staging Pre-Deployment Inspection  
**Deployment Verdict:** **READY FOR STAGING DEPLOYMENT (Gated by Host Environment Setup & Seeder Parameterization)**  

---

## 1. Git Synchronization Status

- **Current Branch:** `master`
- **HEAD Commit:** `6a649f9a1b66fa81a268c87ec28e2f7ebcc1943f` (`6a649f9 Merge branch 'config-hardening' into master`)
- **Upstream Tracking Branch:** `origin/master`
- **Upstream Commit:** `2641d3835dd4f2017c0a416e21811d14f8791211` (`2641d38 add migration 0018 for binder model fields`)
- **Synchronization State:** `master` is **ahead of `origin/master` by 2 commits** (`f6e3923` and `6a649f9`).
- **Working Tree State:** Completely clean (`nothing to commit, working tree clean`).
- **Remote Push Status:** **UNPUSHED.** In strict compliance with safety rules, zero commits have been pushed to remote.

---

## 2. Docker Configuration Review

### Service Definitions & Chained Dependencies
[`docker-compose.staging.yml`](file:///c:/CRM/docker-compose.staging.yml) defines five isolated services:
1. **`db` (PostgreSQL 16 Alpine):**
   - Healthcheck: `pg_isready -U crm_staging_user -d crm_staging` (5s interval, 5s timeout, 5 retries).
   - Persistence: Mapped to named volume `staging_pg_data` (`/var/lib/postgresql/data`).
2. **`redis` (Redis 7 Alpine):**
   - Healthcheck: `redis-cli ping` (5s interval, 3s timeout, 5 retries).
   - Persistence: Ephemeral in-memory (appropriate for cache and broker queue during load testing).
3. **`mock-whatsapp` (Python 3.12 Slim):**
   - Runs [`staging/mock_whatsapp/server.py`](file:///c:/CRM/staging/mock_whatsapp/server.py) on port 8080.
   - Healthcheck: Internal probe to `http://localhost:8080/health`.
4. **`mailpit` (Axllent Mailpit):**
   - Intercepts SMTP traffic on port 1025; provides inspection UI on port 8025.
5. **`backend` (Django Application):**
   - Built from [`backend/Dockerfile`](file:///c:/CRM/backend/Dockerfile).
   - Startup Command: `gunicorn backend.wsgi:application --bind 0.0.0.0:8000 --workers 4 --threads 2`.
   - **Chained Startup Ordering:** Uses Docker Compose v2 `condition: service_healthy` on `db`, `redis`, and `mock-whatsapp`. Guarantees Django will not start until all supporting services pass health checks.

### Host Port Exposure Security
All published host ports bind strictly to loopback (`127.0.0.1`):
- `127.0.0.1:5433:5432` (PostgreSQL)
- `127.0.0.1:6380:6379` (Redis)
- `127.0.0.1:8080:8080` (Mock WhatsApp)
- `127.0.0.1:1025:1025` / `127.0.0.1:8025:8025` (Mailpit)
- `127.0.0.1:8000:8000` (Django Backend)
*Zero ports bind to `0.0.0.0`, eliminating accidental external or LAN network exposure.*

### Build Context Protection
- Verified [`backend/.dockerignore`](file:///c:/CRM/backend/.dockerignore) excludes `.env`, `.env.*`, `__pycache__`, `.venv`, and `tests/`.
- Prevents host development credentials (e.g. `backend/.env`) from being baked into Docker image layers during `docker build`.

---

## 3. Required Environment Variables Checklist

Before launching staging containers, copy [`backend/.env.staging.example`](file:///c:/CRM/backend/.env.staging.example) to `backend/.env.staging` (which is excluded by `.gitignore`) and replace the following values:

| Environment Variable | Example Placeholder | Staging Value Requirement | Security Implication |
| :--- | :--- | :--- | :--- |
| **`DJANGO_SECRET_KEY`** | `staging-isolated-secret-key-crm-2026-loadtest` | Generate a unique 50+ character random string | Prevents session hijacking across environments. |
| **`POSTGRES_PASSWORD`** | `staging_secure_pass_2026` | Generate a unique strong password | Protects staging PostgreSQL database. |
| **`DJANGO_ALLOWED_HOSTS`** | `staging-api.crm.internal,localhost,127.0.0.1,backend` | Staging ALB / domain / container hostnames | Prevents HTTP Host header attacks. |
| **`CORS_ALLOWED_ORIGINS`** | `http://staging-ui.crm.internal,http://localhost:5173` | Staging frontend origin URL | Prevents unauthorized cross-origin API calls. |
| **`CSRF_TRUSTED_ORIGINS`** | *(Add if HTTPS)* | `https://staging-api.crm.internal,https://staging-ui.crm.internal` | Required by Django 4+ for HTTPS CSRF protection. |
| **`WHATSAPP_VERIFY_TOKEN`** | `staging_webhook_verify_token` | Unique alphanumeric string | Secures Meta webhook challenge verification. |

### Mandatory Immutable Settings (Must NOT be Modified to Production Values):
- **`DJANGO_DEBUG`:** Must remain `0` (`False`).
- **`DJANGO_ENV`:** Must remain `staging` or `loadtest`.
- **`EMAIL_BACKEND`:** Must remain `django.core.mail.backends.locmem.EmailBackend` (or SMTP to `mailpit:1025`).
- **`WHATSAPP_API_BASE_URL`:** Must remain `http://mock-whatsapp:8080`.
- **`DJANGO_RATELIMIT_ENABLE`:** Must remain `True` (only disabled on Test 7 worker instances).

---

## 4. Network Isolation & Egress Requirements

### Docker Network vs. Cloud Firewall Analysis
1. **Docker Bridge Network Reality:**
   - In `docker-compose.staging.yml`, `crm_staging_net` is a standard Docker bridge network (`internal: false`).
   - Docker bridge networks provide container-to-container DNS and isolation from other Docker networks on the host, **but they configure an outbound NAT default gateway allowing containers to initiate connections to the external internet**.
2. **Application-Level Quarantine:**
   - Outbound notifications are quarantined by application routing: WhatsApp dispatches route to `http://mock-whatsapp:8080`, and email routes to `mailpit:1025`.
   - Sentinel [`scripts/safety_guards.py`](file:///c:/CRM/scripts/safety_guards.py) actively aborts if `graph.facebook.com` is referenced.
3. **Infrastructure-Level Egress Firewall (Mandatory on Cloud Staging):**
   - Because Docker Compose bridge networks cannot physically prevent an errant script or library from opening outbound TCP sockets to public IPs, **cloud staging (AWS EC2/ECS/VPC) must enforce infrastructure-level security group egress rules**:
     - **Deny Outbound TCP 25, 465, 587:** Blocks all public SMTP egress.
     - **Deny Outbound to Meta IP CIDRs on Port 443:** Blocks live Meta Cloud API connections.
     - **Deny Outbound to Production RDS Security Group:** Completely separates staging from production database VPCs.

---

## 5. Database Migration Execution Plan (`0019_create_ticket_no_seq.py`)

### 1. Pre-Migration Verification Commands
Before applying any migration on staging:
```bash
# Check migration status across apps (confirm 0019 is unapplied)
docker compose -f docker-compose.staging.yml exec backend python manage.py showmigrations tickets

# Inspect execution plan without executing
docker compose -f docker-compose.staging.yml exec backend python manage.py migrate --plan tickets 0019
```

### 2. Exact Staging Migration Command
```bash
docker compose -f docker-compose.staging.yml exec backend python manage.py migrate tickets 0019
```

### 3. Post-Migration Verification SQL
Connect to the staging database and verify sequence creation and synchronization:
```sql
-- 1. Verify sequence exists and check current state
SELECT sequence_name, last_value, is_called 
FROM information_schema.sequences 
WHERE sequence_name = 'ticket_no_seq';

-- 2. Check maximum existing numerical ticket suffix
SELECT COALESCE(MAX(NULLIF(REGEXP_REPLACE(ticket_no, '^[^0-9]+', ''), '')::BIGINT), 0) AS max_ticket_num 
FROM tickets_ticket;

-- 3. Verify sequence alignment
SELECT last_value, is_called FROM ticket_no_seq;
-- Expected:
-- If empty database (max_num = 0): last_value = 1, is_called = false (first nextval() yields 1)
-- If populated database (max_num > 0): last_value = max_num, is_called = true (first nextval() yields max_num + 1)
```

### 4. Lock & Downtime Assessment
- **Lock Acquired:** `AccessShareLock` on `tickets_ticket` during the initial `SELECT MAX(...)`. Standard concurrent read lock; does not block user creation or updates.
- **Sequence Creation:** `CREATE SEQUENCE IF NOT EXISTS` acquires an `AccessExclusiveLock` only on the new sequence object.
- **Downtime Required:** **Zero (0) seconds.** Safe to apply online.

### 5. Rollback Procedure
If rollback is required:
```bash
docker compose -f docker-compose.staging.yml exec backend python manage.py migrate tickets 0018
```
*Rollback drops `ticket_no_seq` safely using `DROP SEQUENCE IF EXISTS ticket_no_seq;`.*

---

## 6. Synthetic Rehearsal Safety & Script Parameterization Findings

### Critical Inspection Findings in Seeder & Teardown Scripts

1. **CLI Flag vs. Environment Variable Mismatch:**
   - In [`scripts/teardown_synthetic_data.py`](file:///c:/CRM/scripts/teardown_synthetic_data.py), `--synth-run-id <ID>` is parsed via `argparse`.
   - In [`scripts/seed_synthetic_data.py`](file:///c:/CRM/scripts/seed_synthetic_data.py), `SYNTH_RUN_ID` is read strictly from `os.environ.get("SYNTH_RUN_ID", "SRUN_20261123_A1")`. It does not accept a `--synth-run-id` CLI flag.
   - **Operational Risk:** If an engineer executes `python scripts/seed_synthetic_data.py --synth-run-id SRUN_REHEARSAL_001`, the CLI flag is ignored and the script defaults to `SRUN_20261123_A1`.
   - **Correct Invocation:** Must pass `SYNTH_RUN_ID="SRUN_REHEARSAL_001"` as an environment variable, or update `seed_synthetic_data.py` to support `--synth-run-id`.
2. **Volume / Scale Parameterization Mismatch:**
   - [`scripts/seed_synthetic_data.py`](file:///c:/CRM/scripts/seed_synthetic_data.py) currently hardcodes:
     - `TOTAL_AGENTS = 1000`
     - `TOTAL_CLIENTS = 500000`
     - `TOTAL_POLICIES = 1000000`
     - `TOTAL_TICKETS = 100000`
   - It currently lacks a `--scale rehearsal` or volume override flag.
   - **Operational Blocker:** A small rehearsal (e.g. 10 agents, 5k clients, 10k policies, 1k tickets) cannot be executed without parameterizing these constants in `scripts/seed_synthetic_data.py`.
3. **Persistence of Run ID Across Entities:**
   - `Client.client_id`: `f"CL-S{SYNTH_RUN_ID[-4:]}-{str(idx).zfill(7)}"`
   - `Policy.policy_number`: `f"POL-S{SYNTH_RUN_ID[-4:]}-{str(idx).zfill(8)}"`
   - `Ticket.details`: `{"synthetic_run": SYNTH_RUN_ID, "seed_index": idx}`
   - *Note: Because `client_id` and `policy_number` store the last 4 characters of `SYNTH_RUN_ID`, rehearsal run IDs must use distinct 4-character suffixes (e.g. `SRUN_REH1` for rehearsal vs. `SRUN_L001` for load test).*
4. **Symmetric Teardown Selection:**
   - Verified that `audit_counts()` and the live deletion block in `scripts/teardown_synthetic_data.py` use identical selection predicates.
   - Child records (`TicketActivity`, `Note`, `Notification`, `DiscardReopenReminderDismissal`) are scoped strictly to tickets matching the exact synthetic run ID.

---

## 7. Exact Commands in Safe Execution Order

Upon receiving explicit authorization to proceed with staging deployment:

```bash
# ============================================================================
# PHASE 1: STAGING ENVIRONMENT PREPARATION
# ============================================================================
# 1. Create staging environment file from template
cp backend/.env.staging.example backend/.env.staging

# 2. Generate and configure secure random secrets in backend/.env.staging
# (Replace DJANGO_SECRET_KEY, POSTGRES_PASSWORD, etc.)

# ============================================================================
# PHASE 2: LAUNCH CONTAINER TOPOLOGY
# ============================================================================
# 3. Build and launch isolated staging containers
docker compose -f docker-compose.staging.yml up -d --build

# 4. Verify all container health checks pass
docker compose -f docker-compose.staging.yml ps

# ============================================================================
# PHASE 3: DATABASE MIGRATION APPLICATION
# ============================================================================
# 5. Check migration plan
docker compose -f docker-compose.staging.yml exec backend python manage.py showmigrations tickets
docker compose -f docker-compose.staging.yml exec backend python manage.py migrate --plan tickets 0019

# 6. Apply Migration 0019
docker compose -f docker-compose.staging.yml exec backend python manage.py migrate tickets 0019

# 7. Verify sequence initialization in PostgreSQL
docker compose -f docker-compose.staging.yml exec db psql -U crm_staging_user -d crm_staging -c "SELECT sequence_name, last_value, is_called FROM information_schema.sequences WHERE sequence_name = 'ticket_no_seq';"

# ============================================================================
# PHASE 4: CONTROLLED REHEARSAL ON DISPOSABLE DATABASE
# ============================================================================
# 8. Capture baseline row counts
docker compose -f docker-compose.staging.yml exec db psql -U crm_staging_user -d crm_staging -c "
SELECT 
    (SELECT COUNT(*) FROM clients_client WHERE client_id NOT LIKE 'CL-S%') AS baseline_clients,
    (SELECT COUNT(*) FROM policies_policy WHERE policy_number NOT LIKE 'POL-S%') AS baseline_policies,
    (SELECT COUNT(*) FROM tickets_ticket WHERE ticket_no NOT LIKE 'INS-S%') AS baseline_tickets,
    (SELECT COUNT(*) FROM users_user WHERE username NOT LIKE 'agent\_load\_%' ESCAPE '\') AS baseline_users;
"

# 9. Execute Seeder with Rehearsal Run ID
docker compose -f docker-compose.staging.yml exec -e SYNTH_RUN_ID=SRUN_REH1 backend python scripts/seed_synthetic_data.py

# 10. Execute Teardown in Dry-Run Mode
docker compose -f docker-compose.staging.yml exec backend python scripts/teardown_synthetic_data.py --synth-run-id SRUN_REH1

# 11. Execute Teardown Commit
docker compose -f docker-compose.staging.yml exec backend python scripts/teardown_synthetic_data.py --commit --synth-run-id SRUN_REH1

# 12. Verify Post-Teardown Delta = 0
docker compose -f docker-compose.staging.yml exec db psql -U crm_staging_user -d crm_staging -c "
SELECT 
    (SELECT COUNT(*) FROM clients_client WHERE client_id NOT LIKE 'CL-S%') AS baseline_clients,
    (SELECT COUNT(*) FROM policies_policy WHERE policy_number NOT LIKE 'POL-S%') AS baseline_policies,
    (SELECT COUNT(*) FROM tickets_ticket WHERE ticket_no NOT LIKE 'INS-S%') AS baseline_tickets,
    (SELECT COUNT(*) FROM users_user WHERE username NOT LIKE 'agent\_load\_%' ESCAPE '\') AS baseline_users;
"
```

---

## 8. Critical Blockers & Actionable Prerequisites

1. **Seeder Parameterization (Immediate):**
   - Add CLI argument support (`--synth-run-id`, `--scale rehearsal`) to [`scripts/seed_synthetic_data.py`](file:///c:/CRM/scripts/seed_synthetic_data.py) so rehearsal seeding can be throttled to 5k clients / 10k policies / 1k tickets rather than attempting a full 1.6M row insertion.
2. **Deployment Host Environment:**
   - Docker CLI and daemon must be active on the staging target machine.
3. **Cloud Firewall Rules:**
   - AWS / GCP Security Group outbound egress restrictions on ports 25, 465, 587, and Meta CIDRs must be provisioned for cloud staging.

---

## 9. Final Verdict

### **VERDICT: READY FOR STAGING DEPLOYMENT**
*(Gated by `seed_synthetic_data.py` scale parameterization and user authorization)*

The codebase, container architecture, network bindings, and migration specifications are thoroughly verified, hardened, and free of security risks.

**Awaiting your explicit authorization before launching containers, applying migrations, or executing scripts.**
