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
from pathlib import Path
from datetime import timedelta, date

# ----------------------------------------------------------------------------
# STEP 1: INITIALIZE DJANGO PROPERLY BEFORE IMPORTING MODELS
# ----------------------------------------------------------------------------
BASE_DIR = Path(__file__).resolve().parent.parent
BACKEND_DIR = BASE_DIR / "backend"
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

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
    if not client_ids:
        print("[!] No synthetic clients found. Please seed clients first.")
        return

    today = date.today()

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

    if not client_ids or not agent_ids:
        print("[!] Synthetic clients or agents missing. Please seed agents and clients first.")
        return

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
            created_tickets = Ticket.objects.bulk_create(ticket_batch, batch_size=BATCH_SIZE)
            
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
