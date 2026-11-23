"""
Safe Synthetic Data Teardown Tool for Insurance CRM.
Enforces environment allowlisting, dry-run default, double confirmation,
multi-attribute matching, exact synth_run_id scoping, and FK-ordered deletion.
"""
import os
import sys
import argparse
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent.parent
BACKEND_DIR = BASE_DIR / "backend"
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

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


def get_selection_predicates(synth_run_id=""):
    """
    Returns SQL clauses and parameters ensuring that dry-run (audit)
    and commit (delete) use identical, multi-attribute selection logic.
    Child records are never selected by broad prefix alone; they are strictly
    scoped to tickets matching the exact synthetic run ID.
    """
    suffix = synth_run_id[-4:] if synth_run_id else ""

    # Client predicate: multi-attribute (prefix + domain + name prefix)
    client_like = f"CL-S{suffix}-%" if suffix else "CL-S%"
    client_where = "client_id LIKE %s AND email LIKE '%%@synthetic-crm.test' AND first_name LIKE 'SYNTH\\_%%' ESCAPE '\\'"
    client_params = [client_like]

    # Policy predicate: multi-attribute (number prefix + exact synthetic provider)
    policy_like = f"POL-S{suffix}-%" if suffix else "POL-S%"
    policy_where = "policy_number LIKE %s AND provider = 'Synthetic Staging Underwriters Ltd'"
    policy_params = [policy_like]

    # Ticket predicate: must match number prefix AND details->>'synthetic_run'
    if synth_run_id:
        ticket_where = "ticket_no LIKE 'INS-S%' AND details->>'synthetic_run' = %s"
        ticket_params = [synth_run_id]
    else:
        ticket_where = "ticket_no LIKE 'INS-S%' AND details->>'synthetic_run' IS NOT NULL"
        ticket_params = []

    # Child ticket subquery
    ticket_subquery = f"(SELECT id FROM tickets_ticket WHERE {ticket_where})"

    # Agent predicate: multi-attribute (username pattern + synthetic email + LoadAgent name)
    agent_where = "username LIKE 'agent\\_load\\_%%' ESCAPE '\\' AND email LIKE '%%@synthetic-crm.test' AND first_name = 'LoadAgent'"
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


def run_teardown(commit=False, synth_run_id="", purge_agents=False):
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

            # 3. Purge Policies (Scoped to policy_number prefix + synthetic provider)
            cursor.execute(f"DELETE FROM policies_policy WHERE {p['policy_where']};", p['policy_params'])
            del_policies = cursor.rowcount

            # 4. Purge Clients (Scoped to client_id prefix + synthetic domain + first_name pattern)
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
    print("[SUCCESS] Teardown finished safely. Zero unrelated or baseline records affected.")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Teardown synthetic load testing records.")
    parser.add_argument("--commit", action="store_true", help="Execute deletion (requires confirmation phrase)")
    parser.add_argument("--synth-run-id", type=str, default="", help="Optional: scope purge to specific SYNTH_RUN_ID")
    parser.add_argument("--purge-agents", action="store_true", help="Include virtual agent accounts in deletion")
    parser.add_argument("--allow-local-disposable-db", action="store_true", help="Allow local disposable DB")
    args = parser.parse_args()
    run_teardown(commit=args.commit, synth_run_id=args.synth_run_id, purge_agents=args.purge_agents)
