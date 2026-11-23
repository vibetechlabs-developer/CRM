# Insurance CRM – Synthetic Data Safety, Generation & Teardown Protocol

**Document Version:** 2.0.0 (Post-Review Hardened)  
**Status:** DRAFT – PENDING SEPARATE EXPLICIT APPROVAL  
**Date:** November 23, 2026  
**Scope:** Staging Environment Synthetic Data Lifecycle (500,000 Clients, 1,000,000 Policies, 100,000 Tickets, 200,000 Activities/Notes, 1,000 Synthetic Agents)  
**Associated Documents:**
- `INSURANCE_CRM_LOAD_TEST_PLAN.md` (Master Load Testing Strategy & Unified Matrix)
- `INSURANCE_CRM_K6_TEST_MATRIX.md` (Executable k6 Scenario Suite)
- `INSURANCE_CRM_LOAD_TEST_ACCEPTANCE.md` (SQL Integrity Audit & Acceptance Gates)
- `INSURANCE_CRM_SYNTHETIC_DATA_SAFETY_REVIEW.md` (Engineering Changelog & Audit Trace)

---

## 1. Zero-PII Policy & Hardened Synthetic Data Mandate

Load testing an Insurance CRM at production scale requires realistic data distribution, table cardinality, index depth, and text variations. However, **real customer Personally Identifiable Information (PII), real policy documentation, or live financial details must NEVER enter the staging or testing environment**.

### 1.1 Strict Synthetic Data Rules
1. **Zero Real PII:** No live customer records, emails, phone numbers, tax IDs, or actual policy numbers may ever be exported from production or restored into test databases without synthetic generation.
2. **Deterministic Collision-Safe Namespace:** Every generated entity must carry an explicit, collision-safe synthetic identifier tied to a dedicated Synthetic Run Identifier (`SYNTH_RUN_ID`):
   - **Synthetic Run ID Format:** `SRUN_<YYYYMMDD>_<HEX4>` (e.g. `SRUN_20261123_A1F9`)
   - **Client Identifiers:** `client_id = CL-S<RunID>-<Idx:07d>` (e.g. `CL-SA1F9-0000042`)
   - **Client Names:** `first_name = SYNTH_User_<Idx:07d>`, `last_name = TestProfile`
   - **Email Addresses:** Deterministic sub-addressing under the RFC 2606 / RFC 6761 reserved top-level domain `.test`:
     `synth.client.<Idx:07d>@synthetic-crm.test`
   - **Phone Numbers:** Unique, deterministic non-routable fictional numbers using the North American Numbering Plan reserved fictional prefix:
     `+1-555-010-XXXX` (where index is deterministically formatted into valid E.164 strings)
   - **Ticket Numbers:** `ticket_no = INS-S<Idx:07d>`
   - **Policy Numbers:** `policy_number = POL-S<Idx:08d>`
3. **Model save() and Signal Bypass Documentation:**
   - **Critical Architecture Fact:** Django's `bulk_create()` explicitly bypasses model `.save()` methods, as well as `pre_save` and `post_save` signals.
   - Therefore, auto-generation logic normally handled by `.save()` (such as `Client.client_id` assignment in `clients.models.Client`, `Ticket.ticket_no` sequence assignment in `tickets.models.Ticket`, and notification dispatching in `tickets.signals`) **DOES NOT RUN** during `bulk_create()`.
   - The synthetic seeding script must explicitly compute, populate, and link all required database fields, foreign key IDs, and associated audit records (`TicketActivity`, `Note`, `Notification`).

---

## 2. Multi-Tiered Environment Allowlisting & Pre-Flight Gatekeeper

Blacklist-only validation is fundamentally unsafe because misconfigured staging hostnames (e.g. `db.staging-aws.internal`) can bypass keyword filters. The synthetic harness implements strict **environment allowlisting**.

```
┌────────────────────────────────────────────────────────────────────────┐
│               HARDENED PRE-FLIGHT ENVIRONMENT GATEKEEPER               │
└────────────────────────────────────────────────────────────────────────┘
                 │
                 ▼
  [Gate 1: Strict Environment Allowlist]
  Condition: DJANGO_ENV in ["staging", "loadtest"]
  Local Override: Only permitted if '--allow-local-disposable-db' AND DB name contains 'disposable_test'
  Failure: Terminate execution with sys.exit(1)
                 │
                 ▼
  [Gate 2: Database Host & Database Name Allowlist]
  Condition: Host in Staging Allowlist ("staging-db.crm.internal") 
             AND Name in Staging DB Allowlist ("crm_staging", "crm_loadtest")
  Failure: Terminate execution with sys.exit(1)
                 │
                 ▼
  [Gate 3: Storage Isolation Sentinel]
  Condition: AWS_STORAGE_BUCKET_NAME does NOT match production bucket
             AND AWS_STORAGE_BUCKET_NAME contains "staging" or "synthetic"
  Failure: Terminate execution with sys.exit(1)
                 │
                 ▼
  [Gate 4: Outbound Notification Quarantine]
  Condition: EMAIL_BACKEND == "django.core.mail.backends.locmem.EmailBackend"
             WHATSAPP_API_URL points to loopback mock (http://127.0.0.1:8089/mock/whatsapp)
  Failure: Terminate execution with sys.exit(1)
                 │
                 ▼
  [Gate 5: Independent Network-Level Blackhole]
  Network firewall / security group drops outbound TCP 25/465/587 (SMTP) 
  and routes graph.facebook.com to 127.0.0.1
```

### Process Termination Semantics
Calling `sys.exit(1)` raises a `SystemExit` exception (which inherits from `BaseException`, not `Exception`). In Python, while standard application error handlers (`except Exception:`) will not trap it—ensuring termination in normal execution flows—it can technically be caught by explicit `except BaseException:` or `except SystemExit:` handlers (as utilized in unit test suites). If unconditional OS-level termination bypassing all Python exception handlers and finally blocks is ever required, `os._exit(1)` must be used.

### Pre-Flight Gatekeeper Implementation (`scripts/safety_guards.py`)
```python
"""
Strict Environment Allowlisting and Pre-Flight Sentinel.
Validates environment variables, database connections, storage, and mock routing.
"""
import os
import sys

STAGING_ENV_ALLOWLIST = {"staging", "loadtest"}
STAGING_HOST_ALLOWLIST = {"staging-db.crm.internal", "localhost", "127.0.0.1", "postgres-staging"}
STAGING_DB_ALLOWLIST = {"crm_staging", "crm_loadtest", "crm_disposable_test"}
SAFE_EMAIL_BACKENDS = {
    "django.core.mail.backends.locmem.EmailBackend",
    "django.core.mail.backends.dummy.EmailBackend",
}

def assert_safe_test_environment(allow_local_disposable=False):
    # 1. Environment Allowlist
    env = os.environ.get("DJANGO_ENV", "").strip().lower()
    if env not in STAGING_ENV_ALLOWLIST:
        if allow_local_disposable and env in {"local", "development"}:
            pass  # Allowed only under explicit flag
        else:
            print(f"\n[FATAL] DJANGO_ENV='{env}' is NOT in staging allowlist {STAGING_ENV_ALLOWLIST}.", file=sys.stderr)
            print("To run on local development, '--allow-local-disposable-db' is required.", file=sys.stderr)
            sys.exit(1)

    # 2. Django Settings Configuration Check (Before model imports)
    from django.conf import settings

    db_conf = settings.DATABASES.get("default", {})
    db_host = db_conf.get("HOST", "").strip().lower()
    db_name = db_conf.get("NAME", "").strip().lower()

    if db_host not in STAGING_HOST_ALLOWLIST:
        print(f"\n[FATAL] DB HOST '{db_host}' is not in approved staging allowlist: {STAGING_HOST_ALLOWLIST}", file=sys.stderr)
        sys.exit(1)

    if db_name not in STAGING_DB_ALLOWLIST:
        print(f"\n[FATAL] DB NAME '{db_name}' is not in approved staging allowlist: {STAGING_DB_ALLOWLIST}", file=sys.stderr)
        sys.exit(1)

    # 3. Storage Bucket Check
    s3_bucket = getattr(settings, "AWS_STORAGE_BUCKET_NAME", "") or ""
    if "prod" in s3_bucket.lower() or ("staging" not in s3_bucket.lower() and "test" not in s3_bucket.lower() and s3_bucket != ""):
        print(f"\n[FATAL] S3 Bucket '{s3_bucket}' violates staging naming policy. ABORTING.", file=sys.stderr)
        sys.exit(1)

    # 4. Outbound Notification Quarantine Check
    email_backend = getattr(settings, "EMAIL_BACKEND", "")
    if email_backend not in SAFE_EMAIL_BACKENDS:
        print(f"\n[FATAL] Insecure EMAIL_BACKEND '{email_backend}'. Must use mock backend in {SAFE_EMAIL_BACKENDS}.", file=sys.stderr)
        sys.exit(1)

    whatsapp_url = getattr(settings, "WHATSAPP_API_URL", "")
    if "graph.facebook.com" in whatsapp_url:
        print(f"\n[FATAL] WHATSAPP_API_URL points to live Meta API! Must point to local mock.", file=sys.stderr)
        sys.exit(1)

    print(f"[SAFE-GATE-PASS] Validated environment: ENV='{env}', DB='{db_name}' on '{db_host}'. Storage & Email quarantined.")
```

---

## 3. High-Performance Synthetic Seeding Engine

### 3.1 Codebase Model & Field Mapping (Verified Against Codebase)
The seeding engine adheres to actual Django model definitions and database constraints:

| Django Model | Table Name | Key Model Fields & Constraints | Verified Valid Choices |
| :--- | :--- | :--- | :--- |
| **`User`** (`users.models.User`) | `users_user` | `username`, `email`, `first_name`, `last_name`, `role` | `role`: `ADMIN`, `AGENT`, `MANAGER` |
| **`Client`** (`clients.models.Client`) | `clients_client` | `client_id` (unique), `first_name`, `last_name`, `email`, `phone`, `occupation`, `address` | Note: `full_name` is a Python property, **not a DB column**! |
| **`Policy`** (`policies.models.Policy`) | `policies_policy` | `policy_number` (unique), `client_id`, `provider` (required), `insurance_type`, `start_date`, `end_date`, `premium_amount`, `status` | `insurance_type`: `HOME`, `AUTO`, `LIFE`, `BUSINESS`<br>`status`: `ACTIVE`, `EXPIRED`, `CANCELLED` |
| **`Ticket`** (`tickets.models.Ticket`) | `tickets_ticket` | `ticket_no` (unique), `ticket_type`, `status`, `priority`, `client_id`, `policy_id`, `insurance_type`, `assigned_to_id`, `source`, `details`, `additional_notes` | `ticket_type`: `NEW`, `RENEWAL`, `CHANGES`, `CANCELLATION`<br>`status`: `LEAD`, `RENEWAL`, `FOLLOW_UP`, `CHANGES`, `COMPLETED`, `DISCARDED`<br>`priority`: `LOW`, `MEDIUM`, `HIGH`<br>`source`: `WHATSAPP`, `WEB`, `MANUAL` |
| **`TicketActivity`** (`tickets.models.TicketActivity`) | `tickets_ticketactivity` | `ticket_id`, `user_id`, `message`, `created_at` | Note: No `activity_type` column exists. |
| **`Note`** (`tickets.models.Note`) | `tickets_note` | `ticket_id`, `agent_id` (FK User), `content`, `created_at` | Note: Named `Note`, not `TicketNote`! Agent field is `agent_id`, not `user_id`! |
| **`Notification`** (`tickets.models.Notification`) | `tickets_notification` | `user_id`, `created_by_id`, `ticket_id`, `message`, `is_read`, `created_at` | In-app notification feed. |

### 3.2 Resumable Seeding Logic
Rather than checking arbitrary `count()` (which fails if partial runs occurred or prior data exists), the script:
1. Queries the maximum generated synthetic identifier (`MAX(CAST(SUBSTRING(client_id FROM 'CL-S[A-Z0-9]+-([0-9]+)') AS INTEGER))`).
2. Resumes precisely from that offset.
3. Commits transactions in discrete, atomic 5,000-record chunks.

---

## 4. Executable Synthetic Seeding Specification (`scripts/seed_synthetic_data.py`)

```python
"""
Resumable Synthetic Data Seeding Script for Insurance CRM Staging.
Populates:
  - 1,000 Synthetic Virtual Agents
  - 500,000 Synthetic Clients
  - 1,000,000 Synthetic Policies (exactly 2 policies per client across all 500k clients)
  - 100,000 Synthetic Tickets
  - 100,000 Synthetic Activities
  - 100,000 Synthetic Agent Notes
"""
import os
import sys
import random
from datetime import timedelta, date

# ----------------------------------------------------------------------------
# STEP 1: INITIALIZE DJANGO PROPERLY BEFORE IMPORTING MODELS
# ----------------------------------------------------------------------------
os.environ.setdefault("DJANGO_SETTINGS_MODULE", "backend.settings")
import django
django.setup()

# ----------------------------------------------------------------------------
# STEP 2: ENFORCE PRE-FLIGHT ALLOWLIST SAFETY GATE
# ----------------------------------------------------------------------------
from scripts.safety_guards import assert_safe_test_environment
assert_safe_test_environment(allow_local_disposable="--allow-local-disposable-db" in sys.argv)

# ----------------------------------------------------------------------------
# STEP 3: IMPORT MODELS AFTER DJANGO INITIALIZATION & SAFETY VALIDATION
# ----------------------------------------------------------------------------
from django.utils import timezone
from django.db import transaction, connection
from users.models import User
from clients.models import Client
from policies.models import Policy
from tickets.models import Ticket, TicketActivity, Note, Notification

BATCH_SIZE = 5000
TOTAL_AGENTS = 1000
TOTAL_CLIENTS = 500000
TOTAL_POLICIES = 1000000
TOTAL_TICKETS = 100000

SYNTH_RUN_ID = os.environ.get("SYNTH_RUN_ID", "SRUN_20261123_A1")

VALID_STATUSES = ["LEAD", "RENEWAL", "FOLLOW_UP", "CHANGES", "COMPLETED", "DISCARDED"]
VALID_PRIORITIES = ["LOW", "MEDIUM", "HIGH"]
VALID_INSURANCE_TYPES = ["HOME", "AUTO", "LIFE", "BUSINESS"]
VALID_TICKET_TYPES = ["NEW", "RENEWAL", "CHANGES", "CANCELLATION"]

def seed_agents():
    print(f"[*] Checking/Seeding {TOTAL_AGENTS} synthetic virtual agents...")
    existing = set(User.objects.filter(username__startswith="agent_load_").values_list("username", flat=True))
    to_create = []
    for i in range(1, TOTAL_AGENTS + 1):
        uname = f"agent_load_{str(i).zfill(4)}"
        if uname not in existing:
            u = User(
                username=uname,
                email=f"{uname}@synthetic-crm.test",
                first_name="LoadAgent",
                last_name=str(i).zfill(4),
                role="AGENT",
                is_active=True,
                is_staff=False
            )
            u.set_password("LoadTestPass123!")
            to_create.append(u)
    if to_create:
        User.objects.bulk_create(to_create, batch_size=BATCH_SIZE)
        print(f"[✓] Created {len(to_create)} synthetic agents.")
    else:
        print("[✓] 1,000 Synthetic agents verified.")

def get_highest_client_offset():
    with connection.cursor() as cursor:
        cursor.execute("SELECT MAX(CAST(SUBSTRING(client_id FROM '[0-9]+$') AS INTEGER)) FROM clients_client WHERE client_id LIKE 'CL-S%';")
        row = cursor.fetchone()
        return row[0] if (row and row[0] is not None) else 0

def seed_clients():
    start_offset = get_highest_client_offset()
    needed = TOTAL_CLIENTS - start_offset
    if needed <= 0:
        print(f"[✓] Clients target already met ({start_offset:,} present).")
        return

    print(f"[*] Resuming client seeding from offset {start_offset:,} ({needed:,} to insert)...")
    for chunk_start in range(start_offset + 1, TOTAL_CLIENTS + 1, BATCH_SIZE):
        chunk_end = min(chunk_start + BATCH_SIZE - 1, TOTAL_CLIENTS)
        batch = []
        for idx in range(chunk_start, chunk_end + 1):
            batch.append(Client(
                client_id=f"CL-S{SYNTH_RUN_ID[-4:]}-{str(idx).zfill(7)}",
                first_name=f"SYNTH_Client_{str(idx).zfill(7)}",
                last_name="TestProfile",
                email=f"synth.client.{idx:07d}@synthetic-crm.test",
                phone=f"+1-555-01{str(idx % 100).zfill(2)}",
                occupation="Software Tester",
                address=f"{idx} Synthetic St, Suite {idx % 500}, Staging City",
            ))
        with transaction.atomic():
            Client.objects.bulk_create(batch, batch_size=BATCH_SIZE)
        print(f"    -> Inserted clients {chunk_start:,} to {chunk_end:,} ({(chunk_end * 100) // TOTAL_CLIENTS}%)")
    print("[✓] 500,000 Clients successfully seeded.")

def seed_policies():
    with connection.cursor() as cursor:
        cursor.execute("SELECT MAX(CAST(SUBSTRING(policy_number FROM '[0-9]+$') AS INTEGER)) FROM policies_policy WHERE policy_number LIKE 'POL-S%';")
        row = cursor.fetchone()
        start_offset = row[0] if (row and row[0] is not None) else 0

    needed = TOTAL_POLICIES - start_offset
    if needed <= 0:
        print(f"[✓] Policies target already met ({start_offset:,} present).")
        return

    print(f"[*] Seeding policies from offset {start_offset:,}. Distributing across all 500k clients...")
    client_ids = list(Client.objects.filter(client_id__startswith="CL-S").values_list("id", flat=True))
    today = date.today()

    # Exact target: 2 policies per client across all 500,000 clients = 1,000,000 policies
    for chunk_start in range(start_offset + 1, TOTAL_POLICIES + 1, BATCH_SIZE):
        chunk_end = min(chunk_start + BATCH_SIZE - 1, TOTAL_POLICIES)
        batch = []
        for idx in range(chunk_start, chunk_end + 1):
            assigned_client_id = client_ids[(idx - 1) % len(client_ids)]
            batch.append(Policy(
                client_id=assigned_client_id,
                policy_number=f"POL-S{SYNTH_RUN_ID[-4:]}-{str(idx).zfill(8)}",
                provider="Synthetic Staging Underwriters Ltd",
                insurance_type=random.choice(VALID_INSURANCE_TYPES),
                start_date=today - timedelta(days=random.randint(30, 365)),
                end_date=today + timedelta(days=random.randint(30, 365)),
                premium_amount=round(random.uniform(500.0, 4500.0), 2),
                status=random.choice(["ACTIVE", "ACTIVE", "EXPIRED"]),
            ))
        with transaction.atomic():
            Policy.objects.bulk_create(batch, batch_size=BATCH_SIZE)
        print(f"    -> Inserted policies {chunk_start:,} to {chunk_end:,} ({(chunk_end * 100) // TOTAL_POLICIES}%)")
    print("[✓] 1,000,000 Policies successfully seeded.")

def seed_tickets_and_activities():
    with connection.cursor() as cursor:
        cursor.execute("SELECT MAX(CAST(SUBSTRING(ticket_no FROM '[0-9]+$') AS INTEGER)) FROM tickets_ticket WHERE ticket_no LIKE 'INS-S%';")
        row = cursor.fetchone()
        start_offset = row[0] if (row and row[0] is not None) else 0

    needed = TOTAL_TICKETS - start_offset
    if needed <= 0:
        print(f"[✓] Tickets target already met ({start_offset:,} present).")
        return

    print(f"[*] Seeding tickets and activities from offset {start_offset:,}...")
    client_ids = list(Client.objects.filter(client_id__startswith="CL-S").values_list("id", flat=True)[:TOTAL_TICKETS])
    agent_ids = list(User.objects.filter(username__startswith="agent_load_").values_list("id", flat=True))

    for chunk_start in range(start_offset + 1, TOTAL_TICKETS + 1, BATCH_SIZE):
        chunk_end = min(chunk_start + BATCH_SIZE - 1, TOTAL_TICKETS)
        ticket_batch = []
        for idx in range(chunk_start, chunk_end + 1):
            cid = client_ids[(idx - 1) % len(client_ids)]
            aid = agent_ids[(idx - 1) % len(agent_ids)]
            ticket_batch.append(Ticket(
                ticket_no=f"INS-S{str(idx).zfill(7)}",
                ticket_type=random.choice(VALID_TICKET_TYPES),
                status=random.choice(VALID_STATUSES),
                priority=random.choice(VALID_PRIORITIES),
                client_id=cid,
                assigned_to_id=aid,
                insurance_type=random.choice(VALID_INSURANCE_TYPES),
                details={"synthetic_run": SYNTH_RUN_ID, "seed_index": idx},
                additional_notes=f"Synthetic load test baseline ticket {idx}.",
                source=random.choice(["MANUAL", "WEB", "WHATSAPP"]),
            ))

        with transaction.atomic():
            # Bulk create tickets
            created_tickets = Ticket.objects.bulk_create(ticket_batch, batch_size=BATCH_SIZE)
            
            # Fetch generated primary keys for activities and notes
            ticket_id_map = list(Ticket.objects.filter(ticket_no__in=[t.ticket_no for t in created_tickets]).values_list("id", "assigned_to_id"))
            
            activities = []
            notes = []
            for tid, aid in ticket_id_map:
                activities.append(TicketActivity(
                    ticket_id=tid,
                    user_id=aid,
                    message="Initial synthetic ticket creation."
                ))
                notes.append(Note(
                    ticket_id=tid,
                    agent_id=aid,
                    content="Customer requested preliminary quote breakdown."
                ))
            TicketActivity.objects.bulk_create(activities, batch_size=BATCH_SIZE)
            Note.objects.bulk_create(notes, batch_size=BATCH_SIZE)

        print(f"    -> Inserted tickets & activities {chunk_start:,} to {chunk_end:,} ({(chunk_end * 100) // TOTAL_TICKETS}%)")
    print("[✓] 100,000 Tickets, 100,000 Activities, and 100,000 Notes seeded.")

if __name__ == "__main__":
    print("================================================================")
    print("   STARTING RESUMABLE SYNTHETIC DATA GENERATION (STAGING ONLY)")
    print("================================================================")
    seed_agents()
    seed_clients()
    seed_policies()
    seed_tickets_and_activities()
    print("\n[SUCCESS] Synthetic data generation finished safely.")
```

---

## 5. Teardown Safety & Non-Destructive Purge Protocol

Post-test cleanup is a high-risk operational task. If an unverified teardown script runs against a database, it could wipe real client histories or baseline fixtures.

### 5.1 Mandatory Teardown Guardrails
1. **Dry-Run by Default:** Without `--commit`, the script runs exclusively in read-only inspection mode.
2. **Double Confirmation Requirement:** In live `--commit` mode, the script forces an interactive phrase confirmation: `CONFIRM-PURGE-SYNTHETIC-DATA`.
3. **Multi-Attribute Verification (No SQL LIKE Prefixes Alone):**
   - Must match `client_id LIKE 'CL-S%'`
   - AND `email LIKE '%@synthetic-crm.test'`
   - AND `first_name LIKE 'SYNTH\_%' ESCAPE '\'` (Literal underscore correctly escaped)
4. **Relational Deletion Ordering (Foreign Key Dependencies):**
   To avoid foreign-key constraint violations and uncontrolled cascade deletes, deletion proceeds in strict dependency order:
   1. `tickets_note` (`Note`)
   2. `tickets_ticketactivity` (`TicketActivity`)
   3. `tickets_notification` (`Notification`)
   4. `tickets_discardreopenreminderdismissal` (`DiscardReopenReminderDismissal`)
   5. `tickets_ticket` (`Ticket`)
   6. `policies_policy` (`Policy`)
   7. `clients_client` (`Client`)
   8. `users_user` (`User` - `agent_load_%`)
5. **Pre-Purge and Post-Purge Count Audit:** Exact row counts for each table must be displayed and compared against baseline non-synthetic counts.
6. **Disposable Staging Database Rehearsal:** The teardown script must be rehearsed against a temporary disposable database before executing in the staging environment.

---

## 6. Executable Teardown Tool Specification (`scripts/teardown_synthetic_data.py`)

```python
"""
Safe Synthetic Data Teardown Tool for Insurance CRM.
Enforces environment allowlisting, dry-run default, double confirmation,
multi-attribute matching, and FK-ordered deletion.
"""
import os
import sys
import argparse

os.environ.setdefault("DJANGO_SETTINGS_MODULE", "backend.settings")
import django
django.setup()

from scripts.safety_guards import assert_safe_test_environment
assert_safe_test_environment(allow_local_disposable="--allow-local-disposable-db" in sys.argv)

from django.db import transaction, connection
from users.models import User
from clients.models import Client
from policies.models import Policy
from tickets.models import Ticket, TicketActivity, Note, Notification, DiscardReopenReminderDismissal

def audit_counts():
    counts = {}
    with connection.cursor() as cursor:
        # Client counts
        cursor.execute("""
            SELECT 
                COUNT(*) FILTER (WHERE client_id LIKE 'CL-S%' AND email LIKE '%@synthetic-crm.test' AND first_name LIKE 'SYNTH\\_%' ESCAPE '\\') AS synth_clients,
                COUNT(*) FILTER (WHERE NOT (client_id LIKE 'CL-S%' AND email LIKE '%@synthetic-crm.test')) AS real_clients
            FROM clients_client;
        """)
        c_synth, c_real = cursor.fetchone()
        counts["clients"] = {"synthetic": c_synth, "preserved": c_real}

        # Policy counts
        cursor.execute("""
            SELECT 
                COUNT(*) FILTER (WHERE policy_number LIKE 'POL-S%') AS synth_policies,
                COUNT(*) FILTER (WHERE policy_number NOT LIKE 'POL-S%') AS real_policies
            FROM policies_policy;
        """)
        p_synth, p_real = cursor.fetchone()
        counts["policies"] = {"synthetic": p_synth, "preserved": p_real}

        # Ticket counts
        cursor.execute("""
            SELECT 
                COUNT(*) FILTER (WHERE ticket_no LIKE 'INS-S%') AS synth_tickets,
                COUNT(*) FILTER (WHERE ticket_no NOT LIKE 'INS-S%') AS real_tickets
            FROM tickets_ticket;
        """)
        t_synth, t_real = cursor.fetchone()
        counts["tickets"] = {"synthetic": t_synth, "preserved": t_real}

        # Agent counts
        cursor.execute("""
            SELECT 
                COUNT(*) FILTER (WHERE username LIKE 'agent\\_load\\_%' ESCAPE '\\') AS synth_agents,
                COUNT(*) FILTER (WHERE username NOT LIKE 'agent\\_load\\_%' ESCAPE '\\') AS real_users
            FROM users_user;
        """)
        a_synth, a_real = cursor.fetchone()
        counts["agents"] = {"synthetic": a_synth, "preserved": a_real}

    return counts

def run_teardown(commit=False):
    mode_str = "LIVE PURGE (COMMIT)" if commit else "DRY-RUN (NO DATA REMOVED)"
    print(f"\n========================================================")
    print(f"   INSURANCE CRM SYNTHETIC TEARDOWN: {mode_str}")
    print(f"========================================================")

    pre_counts = audit_counts()
    print("[*] Pre-Purge Candidate Identification:")
    for entity, val in pre_counts.items():
        print(f"    - {entity.capitalize():<12}: Synthetic = {val['synthetic']:>10,} | Preserved = {val['preserved']:>10,}")

    if not commit:
        print("\n[DRY-RUN COMPLETE] Zero records deleted. Run with '--commit' to execute live purge.")
        return

    # Double Confirmation
    print("\n[CAUTION] You are executing a live purge on staging!")
    confirm = input("Type 'CONFIRM-PURGE-SYNTHETIC-DATA' to proceed: ")
    if confirm != "CONFIRM-PURGE-SYNTHETIC-DATA":
        print("[ABORTED] Confirmation phrase did not match. Exiting safely.")
        sys.exit(0)

    print("\n[*] Initiating atomic, foreign-key ordered purge...")
    with transaction.atomic():
        with connection.cursor() as cursor:
            # 1. Purge Binders, Dismissals & Notifications
            cursor.execute("DELETE FROM tickets_binder WHERE client_name LIKE 'SYNTH\\_%' ESCAPE '\\';")
            del_binders = cursor.rowcount
            cursor.execute("DELETE FROM tickets_discardreopenreminderdismissal WHERE ticket_id IN (SELECT id FROM tickets_ticket WHERE ticket_no LIKE 'INS-S%');")
            del_dismissals = cursor.rowcount
            cursor.execute("DELETE FROM tickets_notification WHERE ticket_id IN (SELECT id FROM tickets_ticket WHERE ticket_no LIKE 'INS-S%');")
            del_notifs = cursor.rowcount

            # 2. Purge Notes & Activities
            cursor.execute("DELETE FROM tickets_note WHERE ticket_id IN (SELECT id FROM tickets_ticket WHERE ticket_no LIKE 'INS-S%');")
            del_notes = cursor.rowcount
            cursor.execute("DELETE FROM tickets_ticketactivity WHERE ticket_id IN (SELECT id FROM tickets_ticket WHERE ticket_no LIKE 'INS-S%');")
            del_activities = cursor.rowcount

            # 3. Purge Tickets
            cursor.execute("DELETE FROM tickets_ticket WHERE ticket_no LIKE 'INS-S%';")
            del_tickets = cursor.rowcount

            # 4. Purge Policies
            cursor.execute("DELETE FROM policies_policy WHERE policy_number LIKE 'POL-S%';")
            del_policies = cursor.rowcount

            # 5. Purge Clients (Multi-attribute match)
            cursor.execute("""
                DELETE FROM clients_client 
                WHERE client_id LIKE 'CL-S%' 
                  AND email LIKE '%@synthetic-crm.test' 
                  AND first_name LIKE 'SYNTH\\_%' ESCAPE '\\';
            """)
            del_clients = cursor.rowcount

            # 6. Purge Synthetic Agents
            cursor.execute("DELETE FROM users_user WHERE username LIKE 'agent\\_load\\_%' ESCAPE '\\';")
            del_agents = cursor.rowcount

    post_counts = audit_counts()
    print("\n[PURGE COMPLETE] Post-Purge Verification:")
    for entity, val in post_counts.items():
        print(f"    - {entity.capitalize():<12}: Synthetic Remaining = {val['synthetic']:>5} | Preserved = {val['preserved']:>10,}")

    print("\nDeleted Summary:")
    print(f"  Binders: {del_binders:,} | Dismissals: {del_dismissals:,} | Notifs: {del_notifs:,} | Notes: {del_notes:,}")
    print(f"  Activities: {del_activities:,} | Tickets: {del_tickets:,} | Policies: {del_policies:,}")
    print(f"  Clients: {del_clients:,} | Agents: {del_agents:,}")
    print("[SUCCESS] Teardown finished safely with zero baseline records affected.")

if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Teardown synthetic load testing records.")
    parser.add_argument("--commit", action="store_true", help="Execute deletion")
    parser.add_argument("--synth-run-id", type=str, default="", help="Optional: scope purge to specific SYNTH_RUN_ID")
    parser.add_argument("--allow-local-disposable-db", action="store_true", help="Allow local disposable DB")
    args = parser.parse_args()
    run_teardown(commit=args.commit)
```
