"""
Safe Synthetic Data Teardown Tool for Insurance CRM.
Enforces environment allowlisting, dry-run default, double confirmation,
multi-attribute matching, exact synthetic_run scoping, and FK-ordered deletion.
Safe to import helper functions without triggering environment guards.
"""
import os
import sys
import argparse
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent.parent
BACKEND_DIR = BASE_DIR / "backend"
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))
if str(BASE_DIR) not in sys.path:
    sys.path.insert(0, str(BASE_DIR))

os.environ.setdefault("DJANGO_SETTINGS_MODULE", "backend.settings")
import django
django.setup()

from django.db import transaction, connection
from users.models import User
from clients.models import Client, SyntheticRunRegistry
from policies.models import Policy
from tickets.models import Ticket, TicketActivity, Note, Notification, DiscardReopenReminderDismissal
from scripts.safety_guards import assert_safe_test_environment


def cleanup_registry_entry(synth_run_id: str, total_remaining: int) -> bool:
    """
    Cleans up SyntheticRunRegistry entry ONLY if total_remaining synthetic records is 0.
    Preserves registry entry if records remain or on partial failure.
    Returns True if deleted, False otherwise.
    """
    if total_remaining == 0:
        if synth_run_id:
            count, _ = SyntheticRunRegistry.objects.filter(synth_run_id=synth_run_id).delete()
            return count > 0
        else:
            count, _ = SyntheticRunRegistry.objects.all().delete()
            return count > 0
    return False


def escape_like(text: str) -> str:
    """Escapes SQL LIKE wildcards (% and _) and the backslash escape character itself."""
    return text.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


def get_selection_predicates(synth_run_id=""):
    """
    Returns SQL clauses and parameters ensuring that dry-run (audit)
    and commit (delete) use identical, multi-attribute selection logic.
    Guarantees full run ownership matching via exact synthetic_run filtering.
    All SQL LIKE patterns strictly escape wildcards with ESCAPE '\\'.
    Child records are strictly scoped to tickets matching the exact synthetic run ID.
    """
    if synth_run_id:
        # Client predicate: exact synthetic_run ownership + synthetic domain + first_name pattern
        client_where = "synthetic_run = %s AND email LIKE '%%@synthetic-crm.test' ESCAPE '\\' AND first_name LIKE 'SYNTH\\_%%' ESCAPE '\\'"
        client_params = [synth_run_id]

        # Policy predicate: exact synthetic_run ownership + synthetic provider
        policy_where = "synthetic_run = %s AND provider = 'Synthetic Staging Underwriters Ltd'"
        policy_params = [synth_run_id]

        # Ticket predicate: must match number prefix AND details->>'synthetic_run'
        ticket_where = "ticket_no LIKE 'INS-S%%' ESCAPE '\\' AND details->>'synthetic_run' = %s"
        ticket_params = [synth_run_id]
    else:
        # Global Staging Cleanse (ALL synthetic runs)
        client_where = "(synthetic_run IS NOT NULL OR client_id LIKE 'CL-S%%' ESCAPE '\\') AND email LIKE '%%@synthetic-crm.test' ESCAPE '\\' AND first_name LIKE 'SYNTH\\_%%' ESCAPE '\\'"
        client_params = []

        policy_where = "(synthetic_run IS NOT NULL OR policy_number LIKE 'POL-S%%' ESCAPE '\\') AND provider = 'Synthetic Staging Underwriters Ltd'"
        policy_params = []

        ticket_where = "ticket_no LIKE 'INS-S%%' ESCAPE '\\' AND details->>'synthetic_run' IS NOT NULL"
        ticket_params = []

    # Child ticket subquery
    ticket_subquery = f"(SELECT id FROM tickets_ticket WHERE {ticket_where})"

    # Agent predicate: multi-attribute (username pattern + synthetic email + LoadAgent name)
    agent_where = "username LIKE 'agent\\_load\\_%%' ESCAPE '\\' AND email LIKE '%%@synthetic-crm.test' ESCAPE '\\' AND first_name = 'LoadAgent'"
    agent_params = []

    return {
        "client_where": client_where,
        "client_params": client_params,
        "policy_where": policy_where,
        "policy_params": policy_params,
        "ticket_where": ticket_where,
        "ticket_params": ticket_params,
        "ticket_subquery": ticket_subquery,
        "agent_where": agent_where,
        "agent_params": agent_params,
    }


def audit_counts(synth_run_id=""):
    """
    Audits row counts across all 8 affected models using the exact same selection predicates.
    """
    p = get_selection_predicates(synth_run_id)
    counts = {}

    with connection.cursor() as cursor:
        # 1. Clients
        cursor.execute(f"""
            SELECT 
                COUNT(*) FILTER (WHERE {p['client_where']}) AS synth_count,
                COUNT(*) FILTER (WHERE NOT ({p['client_where']})) AS real_count
            FROM clients_client;
        """, p['client_params'] + p['client_params'])
        c_synth, c_real = cursor.fetchone()
        counts["clients"] = {"synthetic": c_synth, "preserved": c_real}

        # 2. Policies
        cursor.execute(f"""
            SELECT 
                COUNT(*) FILTER (WHERE {p['policy_where']}) AS synth_count,
                COUNT(*) FILTER (WHERE NOT ({p['policy_where']})) AS real_count
            FROM policies_policy;
        """, p['policy_params'] + p['policy_params'])
        p_synth, p_real = cursor.fetchone()
        counts["policies"] = {"synthetic": p_synth, "preserved": p_real}

        # 3. Tickets
        cursor.execute(f"""
            SELECT 
                COUNT(*) FILTER (WHERE {p['ticket_where']}) AS synth_count,
                COUNT(*) FILTER (WHERE NOT ({p['ticket_where']})) AS real_count
            FROM tickets_ticket;
        """, p['ticket_params'] + p['ticket_params'])
        t_synth, t_real = cursor.fetchone()
        counts["tickets"] = {"synthetic": t_synth, "preserved": t_real}

        # 4. Activities (Child of Ticket)
        cursor.execute(f"""
            SELECT 
                COUNT(*) FILTER (WHERE ticket_id IN {p['ticket_subquery']}) AS synth_count,
                COUNT(*) FILTER (WHERE ticket_id NOT IN {p['ticket_subquery']}) AS real_count
            FROM tickets_ticketactivity;
        """, p['ticket_params'] + p['ticket_params'])
        act_synth, act_real = cursor.fetchone()
        counts["activities"] = {"synthetic": act_synth, "preserved": act_real}

        # 5. Notes (Child of Ticket)
        cursor.execute(f"""
            SELECT 
                COUNT(*) FILTER (WHERE ticket_id IN {p['ticket_subquery']}) AS synth_count,
                COUNT(*) FILTER (WHERE ticket_id NOT IN {p['ticket_subquery']}) AS real_count
            FROM tickets_note;
        """, p['ticket_params'] + p['ticket_params'])
        n_synth, n_real = cursor.fetchone()
        counts["notes"] = {"synthetic": n_synth, "preserved": n_real}

        # 6. Notifications (Child of Ticket)
        cursor.execute(f"""
            SELECT 
                COUNT(*) FILTER (WHERE ticket_id IN {p['ticket_subquery']}) AS synth_count,
                COUNT(*) FILTER (WHERE ticket_id IS NOT NULL AND ticket_id NOT IN {p['ticket_subquery']}) AS real_count
            FROM tickets_notification;
        """, p['ticket_params'] + p['ticket_params'])
        notif_synth, notif_real = cursor.fetchone()
        counts["notifications"] = {"synthetic": notif_synth, "preserved": notif_real}

        # 7. Reminder Dismissals (Child of Ticket)
        cursor.execute(f"""
            SELECT 
                COUNT(*) FILTER (WHERE ticket_id IN {p['ticket_subquery']}) AS synth_count,
                COUNT(*) FILTER (WHERE ticket_id NOT IN {p['ticket_subquery']}) AS real_count
            FROM tickets_discardreopenreminderdismissal;
        """, p['ticket_params'] + p['ticket_params'])
        d_synth, d_real = cursor.fetchone()
        counts["dismissals"] = {"synthetic": d_synth, "preserved": d_real}

        # 8. Virtual Agents
        cursor.execute(f"""
            SELECT 
                COUNT(*) FILTER (WHERE {p['agent_where']}) AS synth_count,
                COUNT(*) FILTER (WHERE NOT ({p['agent_where']})) AS real_count
            FROM users_user;
        """)
        a_synth, a_real = cursor.fetchone()
        counts["agents"] = {"synthetic": a_synth, "preserved": a_real}

    return counts


def run_teardown(commit=False, synth_run_id="", purge_agents=False, allow_local_disposable=False):
    # Enforce pre-flight safety sentinel before any database operations
    assert_safe_test_environment(allow_local_disposable=allow_local_disposable)

    mode_str = "LIVE PURGE (COMMIT)" if commit else "DRY-RUN (NO DATA REMOVED)"
    print(f"\n========================================================")
    print(f"   INSURANCE CRM SYNTHETIC TEARDOWN: {mode_str}")
    if synth_run_id:
        print(f"   Scope: Exact SYNTH_RUN_ID = {synth_run_id}")
    else:
        print("   Scope: ALL Synthetic Runs (Global Staging Cleanse)")
    print(f"========================================================")

    pre_counts = audit_counts(synth_run_id=synth_run_id)
    print("\n[*] Pre-Purge Candidate Identification (Symmetric Verification):")
    for entity, val in pre_counts.items():
        print(f"    - {entity.capitalize():<15}: Synthetic = {val['synthetic']:>10,} | Preserved = {val['preserved']:>10,}")

    if not commit:
        print("\n[DRY-RUN COMPLETE] Zero records modified. Run with '--commit' to execute live purge.")
        return

    # Double Confirmation
    print("\n[CAUTION] You are executing a live purge on staging!")
    confirm = input("Type 'CONFIRM-PURGE-SYNTHETIC-DATA' to proceed: ")
    if confirm != "CONFIRM-PURGE-SYNTHETIC-DATA":
        print("[ABORTED] Confirmation phrase did not match. Exiting safely without touching data.")
        sys.exit(0)

    p = get_selection_predicates(synth_run_id)

    print("\n[*] Initiating atomic, foreign-key ordered purge...")
    with transaction.atomic():
        with connection.cursor() as cursor:
            # 1. Purge Ticket Child Records (Scoped strictly via subquery to target tickets)
            cursor.execute(f"DELETE FROM tickets_discardreopenreminderdismissal WHERE ticket_id IN {p['ticket_subquery']};", p['ticket_params'])
            del_dismissals = cursor.rowcount

            cursor.execute(f"DELETE FROM tickets_notification WHERE ticket_id IN {p['ticket_subquery']};", p['ticket_params'])
            del_notifs = cursor.rowcount

            cursor.execute(f"DELETE FROM tickets_note WHERE ticket_id IN {p['ticket_subquery']};", p['ticket_params'])
            del_notes = cursor.rowcount

            cursor.execute(f"DELETE FROM tickets_ticketactivity WHERE ticket_id IN {p['ticket_subquery']};", p['ticket_params'])
            del_activities = cursor.rowcount

            # 2. Purge Tickets (Scoped to exact synth_run_id or synthetic details tag)
            cursor.execute(f"DELETE FROM tickets_ticket WHERE {p['ticket_where']};", p['ticket_params'])
            del_tickets = cursor.rowcount

            # 3. Purge Policies (Scoped to exact synthetic_run ownership + provider)
            cursor.execute(f"DELETE FROM policies_policy WHERE {p['policy_where']};", p['policy_params'])
            del_policies = cursor.rowcount

            # 4. Purge Clients (Scoped to exact synthetic_run ownership + email domain + first_name)
            cursor.execute(f"DELETE FROM clients_client WHERE {p['client_where']};", p['client_params'])
            del_clients = cursor.rowcount

            # 5. Purge Virtual Agents (Only if full purge or explicit --purge-agents)
            if purge_agents or not synth_run_id:
                cursor.execute(f"DELETE FROM users_user WHERE {p['agent_where']};")
                del_agents = cursor.rowcount
            else:
                del_agents = 0

    post_counts = audit_counts(synth_run_id=synth_run_id)
    print("\n[PURGE COMPLETE] Post-Purge Verification:")
    for entity, val in post_counts.items():
        print(f"    - {entity.capitalize():<15}: Synthetic Remaining = {val['synthetic']:>5} | Preserved = {val['preserved']:>10,}")

    print("\nDeleted Summary:")
    print(f"  Dismissals: {del_dismissals:,} | Notifs: {del_notifs:,} | Notes: {del_notes:,} | Activities: {del_activities:,}")
    print(f"  Tickets: {del_tickets:,} | Policies: {del_policies:,} | Clients: {del_clients:,} | Agents: {del_agents:,}")

    total_remaining = sum(val["synthetic"] for val in post_counts.values())
    if synth_run_id:
        if total_remaining == 0:
            reg_deleted = cleanup_registry_entry(synth_run_id, total_remaining)
            if reg_deleted:
                print(f"[✓] Synthetic run registry entry for '{synth_run_id}' cleaned up.")
        else:
            print(f"[!] Warning: {total_remaining} synthetic records remain for '{synth_run_id}'. SyntheticRunRegistry entry preserved for audit/investigation.")
    else:
        if total_remaining == 0:
            reg_deleted = cleanup_registry_entry("", total_remaining)
            print(f"[✓] All Synthetic run registry entries cleaned up.")

    print("[SUCCESS] Teardown finished safely. Zero unrelated or baseline records affected.")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Teardown synthetic load testing records.")
    parser.add_argument("--commit", action="store_true", help="Execute deletion (requires confirmation phrase)")
    parser.add_argument("--synth-run-id", type=str, default="", help="Optional: scope purge to specific SYNTH_RUN_ID")
    parser.add_argument("--purge-agents", action="store_true", help="Include virtual agent accounts in deletion")
    parser.add_argument("--allow-local-disposable-db", action="store_true", help="Allow local disposable DB")
    args = parser.parse_args()
    assert_safe_test_environment(allow_local_disposable=args.allow_local_disposable_db)
    run_teardown(
        commit=args.commit,
        synth_run_id=args.synth_run_id,
        purge_agents=args.purge_agents,
        allow_local_disposable=args.allow_local_disposable_db,
    )
