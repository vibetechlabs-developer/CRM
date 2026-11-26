"""
Resumable Synthetic Data Seeding Script for Insurance CRM Staging.
Supports:
  - CLI parameters: --scale {rehearsal,full}, --synth-run-id <RUN_ID>, --allow-local-disposable-db
  - Safe defaults: scale='rehearsal' (10 agents, 5k clients, 10k policies, 1k tickets, 1k activities, 1k notes)
  - Full scale profile: 1k agents, 500k clients, 1M policies, 100k tickets, 100k activities, 100k notes
  - Full run ownership: exact synthetic_run field on Client & Policy, exact details->>'synthetic_run' on Ticket
  - Collision-resistant unique keys via deterministic 6-char SHA-256 run tag
  - Scoped resume and idempotency preventing collisions across runs
"""
import os
import sys
import re
import uuid
import random
import hashlib
import argparse
from pathlib import Path
from datetime import timedelta, date, datetime, timezone

# ----------------------------------------------------------------------------
# STEP 1: INITIALIZE DJANGO PROPERLY BEFORE IMPORTING MODELS
# ----------------------------------------------------------------------------
BASE_DIR = Path(__file__).resolve().parent.parent
BACKEND_DIR = BASE_DIR / "backend"
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))
if str(BASE_DIR) not in sys.path:
    sys.path.insert(0, str(BASE_DIR))

os.environ.setdefault("DJANGO_SETTINGS_MODULE", "backend.settings")
import django
django.setup()

# ----------------------------------------------------------------------------
# STEP 2: IMPORT MODELS & HELPERS
# ----------------------------------------------------------------------------
from django.db import transaction, connection, IntegrityError
from users.models import User
from clients.models import Client, SyntheticRunRegistry
from policies.models import Policy
from tickets.models import Ticket, TicketActivity, Note, Notification
from scripts.safety_guards import assert_safe_test_environment

# ----------------------------------------------------------------------------
# STEP 3: DATASET PROFILES & CONFIGURATION
# ----------------------------------------------------------------------------
DATASET_PROFILES = {
    "rehearsal": {
        "agents": 10,
        "clients": 5000,
        "policies": 10000,   # exactly 2 policies per client
        "tickets": 1000,
        "activities": 1000,  # 1 per ticket
        "notes": 1000,       # 1 per ticket
        "batch_size": 1000,
    },
    "full": {
        "agents": 1000,
        "clients": 500000,
        "policies": 1000000, # exactly 2 policies per client
        "tickets": 100000,
        "activities": 100000, # 1 per ticket
        "notes": 100000,      # 1 per ticket
        "batch_size": 5000,
    },
}

RUN_ID_REGEX = re.compile(r"^SRUN_[A-Za-z0-9_-]{4,32}$")

VALID_STATUSES = ["LEAD", "RENEWAL", "FOLLOW_UP", "CHANGES", "COMPLETED", "DISCARDED"]
VALID_PRIORITIES = ["LOW", "MEDIUM", "HIGH"]
VALID_INSURANCE_TYPES = ["HOME", "AUTO", "LIFE", "BUSINESS"]
VALID_TICKET_TYPES = ["NEW", "RENEWAL", "CHANGES", "CANCELLATION"]


# ----------------------------------------------------------------------------
# STEP 4: RUN ID RESOLUTION, TAGGING & ESCAPING
# ----------------------------------------------------------------------------
def escape_like(text: str) -> str:
    """Escapes SQL LIKE wildcards (% and _) and the backslash escape character itself."""
    return text.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


def validate_tag_lengths(tag: str) -> None:
    """
    Proactively validates that identifier formats constructed with the candidate run tag
    do not exceed database schema column length limits:
      - Client.client_id (max_length=20): f"CL-S{tag}-0000001" (12 + len(tag))
      - Policy.policy_number (max_length=50): f"POL-S{tag}-00000001" (14 + len(tag))
      - Ticket.ticket_no (max_length=20): f"INS-S{tag}-0000001" (13 + len(tag))
    Raises ValueError if any identifier exceeds its column max_length.
    """
    client_id_sample = f"CL-S{tag}-0000001"
    policy_no_sample = f"POL-S{tag}-00000001"
    ticket_no_sample = f"INS-S{tag}-0000001"

    if len(client_id_sample) > 20:
        raise ValueError(
            f"Run tag '{tag}' creates client_id '{client_id_sample}' (length {len(client_id_sample)}) exceeding limit of 20 chars."
        )
    if len(policy_no_sample) > 50:
        raise ValueError(
            f"Run tag '{tag}' creates policy_number '{policy_no_sample}' (length {len(policy_no_sample)}) exceeding limit of 50 chars."
        )
    if len(ticket_no_sample) > 20:
        raise ValueError(
            f"Run tag '{tag}' creates ticket_no '{ticket_no_sample}' (length {len(ticket_no_sample)}) exceeding limit of 20 chars."
        )


def get_run_tag(synth_run_id: str) -> str:
    """
    Derives or retrieves a deterministic 6-character uppercase hex tag for synth_run_id.
    Checks SyntheticRunRegistry first if available, otherwise falls back to SHA-256 hash.
    """
    try:
        reg = SyntheticRunRegistry.objects.filter(synth_run_id=synth_run_id).first()
        if reg:
            return reg.run_tag
    except Exception:
        pass
    return hashlib.sha256(synth_run_id.encode("utf-8")).hexdigest()[:6].upper()


def reserve_run_tag(synth_run_id: str) -> str:
    """
    Safely allocates and reserves an isolated, collision-free run_tag in SyntheticRunRegistry.
    1. If synth_run_id is already registered, validates its tag length and returns the existing tag (idempotent resume).
    2. Otherwise, generates candidate 6-character uppercase hex tags using SHA-256 with salt iteration.
    3. Guarantees uniqueness at DB level via SyntheticRunRegistry (unique constraints on synth_run_id and run_tag).
    4. Handles concurrent race conditions and collisions gracefully with atomic savepoints and retry loop.
    5. Fails closed with RuntimeError if 50 consecutive collisions occur.
    """
    # 1. Check if this run is already registered (idempotency / resume support)
    existing = SyntheticRunRegistry.objects.filter(synth_run_id=synth_run_id).first()
    if existing:
        validate_tag_lengths(existing.run_tag)
        return existing.run_tag

    # 2. Iterate candidate generation with salt to resolve any tag collision
    for attempt in range(50):
        salt = "" if attempt == 0 else f"#salt{attempt}"
        candidate = hashlib.sha256(f"{synth_run_id}{salt}".encode("utf-8")).hexdigest()[:6].upper()
        validate_tag_lengths(candidate)
        try:
            with transaction.atomic():
                reg = SyntheticRunRegistry.objects.create(synth_run_id=synth_run_id, run_tag=candidate)
                return reg.run_tag
        except IntegrityError:
            # Check if another concurrent worker registered this exact synth_run_id
            existing = SyntheticRunRegistry.objects.filter(synth_run_id=synth_run_id).first()
            if existing:
                validate_tag_lengths(existing.run_tag)
                return existing.run_tag
            # If tag collided with another run, loop and try next salt
            continue

    raise RuntimeError(f"Failed to allocate unique run_tag for run '{synth_run_id}' after 50 attempts due to tag collisions.")


def validate_synth_run_id(run_id: str) -> str:
    """
    Validates synthetic run ID format.
    Must start with 'SRUN_', followed by 4-32 alphanumeric characters, hyphens, or underscores.
    Rejects SQL injection characters, whitespace, consecutive hyphens, and invalid prefixes.
    """
    if not run_id or not isinstance(run_id, str):
        raise ValueError("SYNTH_RUN_ID cannot be empty.")

    run_id = run_id.strip()
    if "--" in run_id or "/*" in run_id or ";" in run_id or "'" in run_id or '"' in run_id:
        raise ValueError(
            f"Invalid synth_run_id '{run_id}'. Contains disallowed SQL injection or comment sequences."
        )

    if not RUN_ID_REGEX.match(run_id):
        raise ValueError(
            f"Invalid synth_run_id '{run_id}'. Must start with 'SRUN_' followed by 4-32 alphanumeric characters, "
            f"hyphens, or underscores (e.g., 'SRUN_20261123_A1')."
        )
    return run_id


def generate_unique_run_id() -> str:
    """Generates a unique, valid synthetic run ID incorporating timestamp and random entropy."""
    date_part = datetime.now(timezone.utc).strftime("%Y%m%d")
    random_part = uuid.uuid4().hex[:6].upper()
    return f"SRUN_{date_part}_{random_part}"


def resolve_synth_run_id(cli_run_id: str = None, env_run_id: str = None) -> str:
    """
    Resolves synthetic run ID with strict precedence:
    1. Explicit CLI argument (--synth-run-id)
    2. Environment variable passed in or os.environ['SYNTH_RUN_ID']
    3. Auto-generated unique ID (SRUN_<YYYYMMDD>_<HEX>)
    Validates format in all cases.
    """
    if cli_run_id and str(cli_run_id).strip():
        resolved = str(cli_run_id).strip()
    elif env_run_id is not None and str(env_run_id).strip():
        resolved = str(env_run_id).strip()
    elif os.environ.get("SYNTH_RUN_ID", "").strip():
        resolved = os.environ.get("SYNTH_RUN_ID").strip()
    else:
        resolved = generate_unique_run_id()

    return validate_synth_run_id(resolved)


def parse_args(args=None):
    """Parses command-line arguments. 'rehearsal' is the safe default."""
    parser = argparse.ArgumentParser(
        description="Resumable Synthetic Data Seeding Script for Insurance CRM Staging.",
        formatter_class=argparse.ArgumentDefaultsHelpFormatter,
    )
    parser.add_argument(
        "--synth-run-id",
        type=str,
        default=None,
        help="Optional explicit synthetic run ID (format: SRUN_<suffix>). Takes precedence over SYNTH_RUN_ID env var.",
    )
    parser.add_argument(
        "--scale",
        choices=["rehearsal", "full"],
        default="rehearsal",
        help="Dataset scale profile to generate. 'rehearsal' is the safe staging rehearsal default.",
    )
    parser.add_argument(
        "--allow-local-disposable-db",
        action="store_true",
        help="Allow running against an explicitly verified local disposable development database.",
    )
    return parser.parse_args(args)


# ----------------------------------------------------------------------------
# STEP 5: RESUME OFFSET QUERIES (SCOPED TO EXACT FULL RUN OWNERSHIP)
# ----------------------------------------------------------------------------
def get_highest_client_offset(synth_run_id: str) -> int:
    """Queries highest client index scoped strictly to the current synthetic run ownership."""
    with connection.cursor() as cursor:
        if connection.vendor == "postgresql":
            cursor.execute(
                "SELECT COALESCE(MAX(CAST(SUBSTRING(client_id FROM '[0-9]+$') AS INTEGER)), 0) FROM clients_client WHERE synthetic_run = %s;",
                [synth_run_id],
            )
        else:
            cursor.execute(
                "SELECT COALESCE(MAX(CAST(SUBSTR(client_id, -7) AS INTEGER)), 0) FROM clients_client WHERE synthetic_run = %s;",
                [synth_run_id],
            )
        row = cursor.fetchone()
        return row[0] if (row and row[0] is not None) else 0


def get_highest_policy_offset(synth_run_id: str) -> int:
    """Queries highest policy index scoped strictly to the current synthetic run ownership."""
    with connection.cursor() as cursor:
        if connection.vendor == "postgresql":
            cursor.execute(
                "SELECT COALESCE(MAX(CAST(SUBSTRING(policy_number FROM '[0-9]+$') AS INTEGER)), 0) FROM policies_policy WHERE synthetic_run = %s;",
                [synth_run_id],
            )
        else:
            cursor.execute(
                "SELECT COALESCE(MAX(CAST(SUBSTR(policy_number, -8) AS INTEGER)), 0) FROM policies_policy WHERE synthetic_run = %s;",
                [synth_run_id],
            )
        row = cursor.fetchone()
        return row[0] if (row and row[0] is not None) else 0


def get_highest_ticket_offset(synth_run_id: str) -> int:
    """Queries highest ticket index scoped strictly to the current synthetic run ID."""
    with connection.cursor() as cursor:
        if connection.vendor == "postgresql":
            cursor.execute(
                """
                SELECT COALESCE(
                    MAX(CAST(details->>'seed_index' AS INTEGER)),
                    MAX(CAST(SUBSTRING(ticket_no FROM '[0-9]+$') AS INTEGER)),
                    0
                )
                FROM tickets_ticket
                WHERE ticket_no LIKE 'INS-S%%' ESCAPE '\\' AND details->>'synthetic_run' = %s;
                """,
                [synth_run_id],
            )
        else:
            cursor.execute(
                "SELECT COALESCE(MAX(CAST(SUBSTR(ticket_no, -7) AS INTEGER)), 0) FROM tickets_ticket WHERE details->>'synthetic_run' = %s;",
                [synth_run_id],
            )
        row = cursor.fetchone()
        return row[0] if (row and row[0] is not None) else 0


# ----------------------------------------------------------------------------
# STEP 6: BATCH BUILDERS (PURE / TESTABLE / FULL RUN OWNERSHIP)
# ----------------------------------------------------------------------------
def build_client_batch(chunk_start: int, chunk_end: int, synth_run_id: str, run_tag: str = None):
    """Constructs a list of Client model instances with full synthetic_run ownership."""
    if not run_tag:
        run_tag = get_run_tag(synth_run_id)
    batch = []
    for idx in range(chunk_start, chunk_end + 1):
        batch.append(Client(
            client_id=f"CL-S{run_tag}-{str(idx).zfill(7)}",
            synthetic_run=synth_run_id,
            first_name=f"SYNTH_Client_{str(idx).zfill(7)}",
            last_name="TestProfile",
            email=f"synth.client.{idx:07d}@synthetic-crm.test",
            phone=f"+1-555-01{str(idx % 100).zfill(2)}",
            occupation="Software Tester",
            address=f"{idx} Synthetic St, Suite {idx % 500}, Staging City",
        ))
    return batch


def build_policy_batch(chunk_start: int, chunk_end: int, synth_run_id: str, client_ids: list, run_tag: str = None, today: date = None):
    """Constructs a list of Policy model instances with full synthetic_run ownership."""
    if today is None:
        today = date.today()
    if not run_tag:
        run_tag = get_run_tag(synth_run_id)
    batch = []
    num_clients = len(client_ids)
    for idx in range(chunk_start, chunk_end + 1):
        assigned_client_id = client_ids[(idx - 1) % num_clients]
        batch.append(Policy(
            client_id=assigned_client_id,
            synthetic_run=synth_run_id,
            policy_number=f"POL-S{run_tag}-{str(idx).zfill(8)}",
            provider="Synthetic Staging Underwriters Ltd",
            insurance_type=random.choice(VALID_INSURANCE_TYPES),
            start_date=today - timedelta(days=random.randint(30, 365)),
            end_date=today + timedelta(days=random.randint(30, 365)),
            premium_amount=round(random.uniform(500.0, 4500.0), 2),
            status=random.choice(["ACTIVE", "ACTIVE", "EXPIRED"]),
        ))
    return batch


def build_ticket_batch(chunk_start: int, chunk_end: int, synth_run_id: str, client_ids: list, agent_ids: list, run_tag: str = None):
    """Constructs a list of Ticket model instances for a given index range."""
    if not run_tag:
        run_tag = get_run_tag(synth_run_id)
    ticket_batch = []
    num_clients = len(client_ids)
    num_agents = len(agent_ids)
    for idx in range(chunk_start, chunk_end + 1):
        cid = client_ids[(idx - 1) % num_clients]
        aid = agent_ids[(idx - 1) % num_agents]
        ticket_batch.append(Ticket(
            ticket_no=f"INS-S{run_tag}-{str(idx).zfill(7)}",
            ticket_type=random.choice(VALID_TICKET_TYPES),
            status=random.choice(VALID_STATUSES),
            priority=random.choice(VALID_PRIORITIES),
            client_id=cid,
            assigned_to_id=aid,
            insurance_type=random.choice(VALID_INSURANCE_TYPES),
            details={"synthetic_run": synth_run_id, "seed_index": idx},
            additional_notes=f"Synthetic load test baseline ticket {idx} ({synth_run_id}).",
            source=random.choice(["MANUAL", "WEB", "WHATSAPP"]),
        ))
    return ticket_batch


# ----------------------------------------------------------------------------
# STEP 7: SEEDING PROCEDURES
# ----------------------------------------------------------------------------
def seed_agents(total_agents: int, batch_size: int = 1000):
    print(f"[*] Checking/Seeding {total_agents:,} synthetic virtual agents...")
    existing = set(User.objects.filter(username__startswith="agent_load_").values_list("username", flat=True))
    to_create = []
    for i in range(1, total_agents + 1):
        uname = f"agent_load_{str(i).zfill(4)}"
        if uname not in existing:
            u = User(
                username=uname,
                email=f"{uname}@synthetic-crm.test",
                first_name="LoadAgent",
                last_name=str(i).zfill(4),
                role="AGENT",
                is_active=True,
                is_staff=False,
            )
            u.set_password("LoadTestPass123!")
            to_create.append(u)
    if to_create:
        User.objects.bulk_create(to_create, batch_size=batch_size)
        print(f"[✓] Created {len(to_create):,} synthetic agents.")
    else:
        print(f"[✓] {total_agents:,} Synthetic agents verified.")


def seed_clients(total_clients: int, synth_run_id: str, batch_size: int = 1000, run_tag: str = None):
    if not run_tag:
        run_tag = get_run_tag(synth_run_id)
    start_offset = get_highest_client_offset(synth_run_id)
    needed = total_clients - start_offset
    if needed <= 0:
        print(f"[✓] Clients target already met ({start_offset:,} present for run {synth_run_id}).")
        return

    print(f"[*] Resuming client seeding for run {synth_run_id} from offset {start_offset:,} ({needed:,} to insert, batch={batch_size:,})...")
    for chunk_start in range(start_offset + 1, total_clients + 1, batch_size):
        chunk_end = min(chunk_start + batch_size - 1, total_clients)
        batch = build_client_batch(chunk_start, chunk_end, synth_run_id, run_tag=run_tag)
        with transaction.atomic():
            Client.objects.bulk_create(batch, batch_size=batch_size)
        print(f"    -> Inserted clients {chunk_start:,} to {chunk_end:,} ({(chunk_end * 100) // total_clients}%)")
    print(f"[✓] {total_clients:,} Clients successfully seeded for run {synth_run_id}.")


def seed_policies(total_policies: int, synth_run_id: str, batch_size: int = 1000, run_tag: str = None):
    if not run_tag:
        run_tag = get_run_tag(synth_run_id)
    start_offset = get_highest_policy_offset(synth_run_id)
    needed = total_policies - start_offset
    if needed <= 0:
        print(f"[✓] Policies target already met ({start_offset:,} present for run {synth_run_id}).")
        return

    print(f"[*] Seeding policies for run {synth_run_id} from offset {start_offset:,}...")
    client_ids = list(Client.objects.filter(synthetic_run=synth_run_id).order_by("id").values_list("id", flat=True))
    if not client_ids:
        raise RuntimeError(
            f"No synthetic clients found for run '{synth_run_id}'. Seed clients for this run before seeding policies."
        )

    today = date.today()
    for chunk_start in range(start_offset + 1, total_policies + 1, batch_size):
        chunk_end = min(chunk_start + batch_size - 1, total_policies)
        batch = build_policy_batch(chunk_start, chunk_end, synth_run_id, client_ids, run_tag=run_tag, today=today)
        with transaction.atomic():
            Policy.objects.bulk_create(batch, batch_size=batch_size)
        print(f"    -> Inserted policies {chunk_start:,} to {chunk_end:,} ({(chunk_end * 100) // total_policies}%)")
    print(f"[✓] {total_policies:,} Policies successfully seeded for run {synth_run_id}.")


def seed_tickets_and_activities(total_tickets: int, synth_run_id: str, batch_size: int = 1000, run_tag: str = None):
    if not run_tag:
        run_tag = get_run_tag(synth_run_id)
    start_offset = get_highest_ticket_offset(synth_run_id)
    needed = total_tickets - start_offset
    if needed <= 0:
        print(f"[✓] Tickets target already met ({start_offset:,} present for run {synth_run_id}).")
        return

    print(f"[*] Seeding tickets and activities for run {synth_run_id} from offset {start_offset:,}...")
    client_ids = list(Client.objects.filter(synthetic_run=synth_run_id).order_by("id").values_list("id", flat=True)[:total_tickets])
    if not client_ids:
        raise RuntimeError(
            f"No synthetic clients found for run '{synth_run_id}'. Seed clients for this run before seeding tickets."
        )

    agent_ids = list(User.objects.filter(username__startswith="agent_load_").order_by("id").values_list("id", flat=True))
    if not agent_ids:
        raise RuntimeError("No synthetic agents found. Seed agents before seeding tickets.")

    ticket_like_pattern = f"INS-S{escape_like(run_tag)}-%"

    for chunk_start in range(start_offset + 1, total_tickets + 1, batch_size):
        chunk_end = min(chunk_start + batch_size - 1, total_tickets)
        ticket_batch = build_ticket_batch(chunk_start, chunk_end, synth_run_id, client_ids, agent_ids, run_tag=run_tag)

        with transaction.atomic():
            Ticket.objects.bulk_create(ticket_batch, batch_size=batch_size)
            
            # Efficient run-scoped query avoiding materializing thousands of string IDs in Python
            if connection.vendor == "postgresql":
                with connection.cursor() as cursor:
                    cursor.execute(
                        """
                        SELECT id, assigned_to_id
                        FROM tickets_ticket
                        WHERE ticket_no LIKE %s ESCAPE '\\'
                          AND details->>'synthetic_run' = %s
                          AND CAST(details->>'seed_index' AS INTEGER) BETWEEN %s AND %s
                        ORDER BY id;
                        """,
                        [ticket_like_pattern, synth_run_id, chunk_start, chunk_end],
                    )
                    ticket_id_map = cursor.fetchall()
            else:
                ticket_id_map = list(
                    Ticket.objects.filter(
                        ticket_no__startswith=f"INS-S{run_tag}-",
                        details__synthetic_run=synth_run_id,
                        details__seed_index__gte=chunk_start,
                        details__seed_index__lte=chunk_end,
                    ).order_by("id").values_list("id", "assigned_to_id")
                )

            activities = []
            notes = []
            for tid, aid in ticket_id_map:
                activities.append(TicketActivity(
                    ticket_id=tid,
                    user_id=aid,
                    message=f"Initial synthetic ticket creation ({synth_run_id}).",
                ))
                notes.append(Note(
                    ticket_id=tid,
                    agent_id=aid,
                    content=f"Customer requested preliminary quote breakdown ({synth_run_id}).",
                ))
            TicketActivity.objects.bulk_create(activities, batch_size=batch_size)
            Note.objects.bulk_create(notes, batch_size=batch_size)
        print(f"    -> Inserted tickets & activities {chunk_start:,} to {chunk_end:,} ({(chunk_end * 100) // total_tickets}%)")
    print(f"[✓] {total_tickets:,} Tickets, {total_tickets:,} Activities, and {total_tickets:,} Notes seeded for run {synth_run_id}.")


# ----------------------------------------------------------------------------
# STEP 8: ORCHESTRATION WITH PRE-FLIGHT SENTINEL
# ----------------------------------------------------------------------------
def run_seed(scale: str = "rehearsal", synth_run_id: str = None, allow_local_disposable: bool = False):
    """
    Executes synthetic data generation for the chosen scale profile.
    Enforces the pre-flight safety sentinel before any database operations.
    """
    # Fail-closed safety sentinel check
    assert_safe_test_environment(allow_local_disposable=allow_local_disposable)

    if scale not in DATASET_PROFILES:
        raise ValueError(f"Unknown scale profile '{scale}'. Allowed: {list(DATASET_PROFILES.keys())}")

    profile = DATASET_PROFILES[scale]
    resolved_id = resolve_synth_run_id(cli_run_id=synth_run_id)
    reserved_tag = reserve_run_tag(resolved_id)

    print("================================================================")
    print("   STARTING RESUMABLE SYNTHETIC DATA GENERATION (STAGING ONLY)")
    print(f"   Scale Profile : {scale.upper()}")
    print(f"   Synth Run ID  : {resolved_id}")
    print(f"   Run Tag (Hex) : {reserved_tag}")
    print(f"   Target Volume : {profile['agents']:,} Agents, {profile['clients']:,} Clients, "
          f"{profile['policies']:,} Policies, {profile['tickets']:,} Tickets")
    print("================================================================")

    seed_agents(total_agents=profile["agents"], batch_size=profile["batch_size"])
    seed_clients(total_clients=profile["clients"], synth_run_id=resolved_id, batch_size=profile["batch_size"], run_tag=reserved_tag)
    seed_policies(total_policies=profile["policies"], synth_run_id=resolved_id, batch_size=profile["batch_size"], run_tag=reserved_tag)
    seed_tickets_and_activities(total_tickets=profile["tickets"], synth_run_id=resolved_id, batch_size=profile["batch_size"], run_tag=reserved_tag)

    print("\n================================================================")
    print("   SYNTHETIC DATA SEEDING COMPLETE")
    print(f"   Scale Profile : {scale.upper()}")
    print(f"   Synth Run ID  : {resolved_id}")
    print(f"   Teardown Cmd  : python scripts/teardown_synthetic_data.py --synth-run-id {resolved_id}")
    print("================================================================\n")


if __name__ == "__main__":
    cli_args = parse_args()
    assert_safe_test_environment(allow_local_disposable=cli_args.allow_local_disposable_db)
    chosen_run_id = resolve_synth_run_id(cli_run_id=cli_args.synth_run_id)
    run_seed(
        scale=cli_args.scale,
        synth_run_id=chosen_run_id,
        allow_local_disposable=cli_args.allow_local_disposable_db,
    )
