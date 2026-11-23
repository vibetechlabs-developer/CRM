# Insurance CRM – Load Testing Acceptance Criteria & Data Integrity Verification

**Document Version:** 2.0.0 (Post-Review Hardened)  
**Status:** DRAFT – PENDING SEPARATE EXPLICIT APPROVAL  
**Date:** November 23, 2026  
**Scope:** Post-Test Validation, Acceptance Matrices (10 to 1,000 VUs, 100 tickets/min, 8-Hr Soak), Automated SQL Integrity Suite  
**Associated Documents:**
- `INSURANCE_CRM_LOAD_TEST_PLAN.md` (Master Load Testing Strategy & Unified Matrix)
- `INSURANCE_CRM_K6_TEST_MATRIX.md` (Executable k6 Scenario Suite)
- `INSURANCE_CRM_SYNTHETIC_DATA_SAFETY.md` (Synthetic Data Generation & Teardown Protocol)
- `INSURANCE_CRM_LOAD_TEST_FINAL_REVIEW.md` (Engineering Changelog & Audit Trace)

---

## 1. Post-Test Data Integrity Verification Mandate

High-throughput load testing can easily mask subtle data corruption issues—such as sequence race conditions, duplicate status activities, orphan records, or broken client-ticket relationships—under high concurrency. 

A load test run is classified as **FAILED** if any data corruption, sequence collision, orphan record, or authorization leak occurs, regardless of how fast API response times appear.

### Post-Test Integrity Checklist (The 8 Pillars)
1. **Unique Ticket Numbering:** Zero duplicate `ticket_no` values across both standard (`INS-XXXXX`) and synthetic (`INS-SXXXXXXX`) formats.
2. **Zero Orphan Records:** Every `Ticket` must resolve to a valid `Client`, every `Policy` must resolve to a valid `Client`, and all child activities, notes, and notifications must resolve to valid parent records.
3. **Valid Foreign Key Relational Bounds:** No dangling foreign keys across `tickets_ticketactivity`, `tickets_note`, `tickets_notification`, `tickets_discardreopenreminderdismissal`, or `policies_policy`.
4. **Zero Duplicate Activity Logs:** A single ticket status transition must produce exactly one activity record.
5. **Valid Status Transitions:** All ticket state changes must adhere strictly to valid state machine transitions (e.g., tickets in `COMPLETED` cannot silently revert without Admin privilege).
6. **No Lost or Duplicated Form Ingestions:** Form submissions ($N_{\text{submitted}}$) must produce idempotent results; multiple identical form submissions within a debounce window must not create runaway duplicate tickets.
7. **Strict Cross-Agent Data Isolation:** No agent may retrieve, inspect, or modify tickets outside their assigned scope.
8. **Zero Dropped Iterations in Arrival-Rate Tests:** The test runner must achieve 100% of target iteration rate without client-side generator starvation.

---

## 2. Automated SQL Data Integrity Audit Suite

Run this automated SQL test suite immediately following the conclusion of any load test. All queries must return `0` violations for a test to pass.

```sql
-- ============================================================================
-- INSURANCE CRM POST-LOAD-TEST DATA INTEGRITY AUDIT SUITE
-- Execution Environment: PostgreSQL 16+ Staging Database
-- ============================================================================

-- ----------------------------------------------------------------------------
-- 1. UNIQUE TICKET NUMBER INTEGRITY
-- Checks for duplicate ticket numbers across all formats (INS-XXXXX and INS-SXXXXXXX)
-- ----------------------------------------------------------------------------
SELECT 
    '1. Duplicate Ticket Numbers' AS audit_check,
    ticket_no, 
    COUNT(*) AS duplicate_count
FROM tickets_ticket
GROUP BY ticket_no
HAVING COUNT(*) > 1;
-- PASS CONDITION: 0 rows returned.

-- ----------------------------------------------------------------------------
-- 2. ORPHAN RECORD AUDIT (Tickets without valid Clients)
-- ----------------------------------------------------------------------------
SELECT 
    '2. Orphan Tickets' AS audit_check,
    t.id AS ticket_id,
    t.ticket_no,
    t.client_id
FROM tickets_ticket t
LEFT JOIN clients_client c ON t.client_id = c.id
WHERE c.id IS NULL;
-- PASS CONDITION: 0 rows returned.

-- ----------------------------------------------------------------------------
-- 3. ORPHAN POLICY AUDIT (Policies without valid Clients)
-- ----------------------------------------------------------------------------
SELECT 
    '3. Orphan Policies' AS audit_check,
    p.id AS policy_id,
    p.policy_number,
    p.client_id
FROM policies_policy p
LEFT JOIN clients_client c ON p.client_id = c.id
WHERE c.id IS NULL;
-- PASS CONDITION: 0 rows returned.

-- ----------------------------------------------------------------------------
-- 4. DANGLING TICKET-POLICY RELATIONSHIP AUDIT
-- Detects tickets referencing a policy that does not exist or belongs to another client
-- ----------------------------------------------------------------------------
SELECT 
    '4. Mismatched Ticket-Policy' AS audit_check,
    t.id AS ticket_id,
    t.ticket_no,
    t.policy_id,
    t.client_id AS ticket_client_id,
    p.client_id AS policy_client_id
FROM tickets_ticket t
JOIN policies_policy p ON t.policy_id = p.id
WHERE t.client_id <> p.client_id;
-- PASS CONDITION: 0 rows returned (Tickets must belong to the same client as their policy).

-- ----------------------------------------------------------------------------
-- 5. ORPHAN ACTIVITY, NOTE, NOTIFICATION & DISMISSAL AUDIT
-- ----------------------------------------------------------------------------
SELECT '5a. Orphan Activities' AS audit_check, a.id, a.ticket_id
FROM tickets_ticketactivity a
LEFT JOIN tickets_ticket t ON a.ticket_id = t.id
WHERE t.id IS NULL
UNION ALL
SELECT '5b. Orphan Notes' AS audit_check, n.id, n.ticket_id
FROM tickets_note n
LEFT JOIN tickets_ticket t ON n.ticket_id = t.id
WHERE t.id IS NULL
UNION ALL
SELECT '5c. Orphan Notifications' AS audit_check, notif.id, notif.ticket_id
FROM tickets_notification notif
LEFT JOIN tickets_ticket t ON notif.ticket_id = t.id
WHERE notif.ticket_id IS NOT NULL AND t.id IS NULL
UNION ALL
SELECT '5d. Orphan Dismissals' AS audit_check, d.id, d.ticket_id
FROM tickets_discardreopenreminderdismissal d
LEFT JOIN tickets_ticket t ON d.ticket_id = t.id
WHERE t.id IS NULL;
-- PASS CONDITION: 0 rows returned.

-- ----------------------------------------------------------------------------
-- 6. DUPLICATE STATUS ACTIVITY DETECTION (HEURISTIC ANOMALY INDICATOR)
-- Note: This is a heuristic indicator for detecting potential double-submit race conditions.
-- It flags multiple status changes for the exact same ticket within the same second.
-- ----------------------------------------------------------------------------
SELECT 
    '6. Duplicate Status Activity (Heuristic Indicator)' AS audit_check,
    ticket_id,
    message,
    date_trunc('second', created_at) AS event_second,
    COUNT(*) AS occurrence_count
FROM tickets_ticketactivity
WHERE message LIKE 'Status changed to %'
GROUP BY ticket_id, message, date_trunc('second', created_at)
HAVING COUNT(*) > 1;
-- EVALUATION: 0 rows returned = Clean. Any rows returned indicate potential duplicate submission bursts.

-- ----------------------------------------------------------------------------
-- 7. POSTGRESQL SEQUENCE ALIGNMENT (DEFINITIVE AUDIT WITH IS_CALLED EVALUATION)
-- Verifies sequence synchronization under concurrency:
-- Note: In PostgreSQL, sequence gaps are NORMAL and EXPECTED during rollbacks or
-- multi-threaded sequence caching. 
-- Crucial: If is_called = false, nextval() will return seq_current directly.
-- If is_called = true, nextval() will return seq_current + 1.
-- ----------------------------------------------------------------------------
WITH seq_check AS (
    SELECT 
        last_value AS seq_current,
        is_called
    FROM ticket_no_seq
),
max_standard_ticket AS (
    SELECT 
        COALESCE(MAX(CAST(SUBSTRING(ticket_no FROM '^INS-([0-9]+)$') AS BIGINT)), 0) AS max_num
    FROM tickets_ticket
    WHERE ticket_no ~ '^INS-[0-9]+$'
)
SELECT 
    '7. Sequence Health' AS audit_check,
    s.seq_current,
    s.is_called,
    m.max_num,
    CASE 
        -- If sequence was never called (is_called = false), nextval() will yield seq_current.
        -- Therefore seq_current must be strictly greater than max_num to prevent collision.
        WHEN s.is_called = false AND s.seq_current > m.max_num THEN 'IN_SYNC_READY'
        WHEN s.is_called = false AND s.seq_current <= m.max_num THEN 'OUT_OF_SYNC_COLLISION_RISK'
        -- If sequence was called (is_called = true), nextval() will yield seq_current + 1.
        -- Therefore seq_current must be greater than or equal to max_num.
        WHEN s.is_called = true AND s.seq_current >= m.max_num THEN 'IN_SYNC_OR_AHEAD'
        ELSE 'OUT_OF_SYNC_LAGGING' 
    END AS sequence_status
FROM seq_check s, max_standard_ticket m;
-- PASS CONDITION: sequence_status IN ('IN_SYNC_READY', 'IN_SYNC_OR_AHEAD').

-- ----------------------------------------------------------------------------
-- 8. FORM INGESTION DUPLICATE SUBMISSION CHECK (HEURISTIC ANOMALY INDICATOR)
-- Note: This is a heuristic indicator for detecting un-debounced rapid duplicate submissions.
-- Identifies if the same client has more than 3 form tickets created in the same minute.
-- ----------------------------------------------------------------------------
SELECT 
    '8. Rapid Duplicate Form Tickets (Heuristic Indicator)' AS audit_check,
    client_id,
    ticket_type,
    insurance_type,
    date_trunc('minute', created_at) AS submission_minute,
    COUNT(*) AS identical_submissions
FROM tickets_ticket
WHERE source = 'WEB'
GROUP BY client_id, ticket_type, insurance_type, date_trunc('minute', created_at)
HAVING COUNT(*) > 3;
-- EVALUATION: 0 rows returned = Clean. Any rows returned indicate duplicate client burst submissions to investigate.
```

---

## 3. Comprehensive Cross-Agent Authorization Verification Suite (`scripts/verify_agent_isolation.py`)

Under high concurrency and connection pooling, query leaks, session contamination, or missing object-level permission checks could expose one agent's customer data to another.

The test harness asserts **strict isolation** across all mutating and non-mutating ticket endpoints:
1. Agent A cannot list Agent B's tickets in ticket search/list.
2. Agent A receives HTTP 404/403 attempting to retrieve Agent B's ticket details.
3. Agent A receives HTTP 404/403 attempting to update Agent B's ticket fields.
4. Agent A receives HTTP 404/403 attempting to change Agent B's ticket status.
5. Agent A receives HTTP 404/403 attempting to add notes to Agent B's ticket.
6. Agent A receives HTTP 404/403 attempting to reassign Agent B's ticket.
7. Agent A receives HTTP 200 accessing their own assigned ticket.
8. Admin / Manager receives HTTP 200 accessing both Agent A's and Agent B's tickets.

### Crucial Test Fixture Guard
**If a required test fixture is missing (e.g. Agent B has no tickets assigned), the test MUST fail closed with an error code. It must NEVER report a false-positive pass.**

```python
"""
Comprehensive Cross-Agent Authorization and Data Isolation Test.
Verifies object-level permission enforcement and query scoping across all ticket endpoints.
"""
import sys
import requests

BASE_URL = "http://localhost:8000"

def run_cross_agent_isolation_suite():
    print("==================================================================")
    print("   STARTING COMPREHENSIVE CROSS-AGENT AUTHORIZATION AUDIT")
    print("==================================================================")

    session_a = requests.Session()
    session_b = requests.Session()
    session_admin = requests.Session()

    # Step 1: CSRF Handshake
    csrf_token_a = session_a.get(f"{BASE_URL}/api/auth/csrf/").cookies.get("csrftoken")
    csrf_token_b = session_b.get(f"{BASE_URL}/api/auth/csrf/").cookies.get("csrftoken")
    csrf_token_admin = session_admin.get(f"{BASE_URL}/api/auth/csrf/").cookies.get("csrftoken")

    headers_a = {"X-CSRFToken": csrf_token_a or "", "Content-Type": "application/json"}
    headers_b = {"X-CSRFToken": csrf_token_b or "", "Content-Type": "application/json"}
    headers_admin = {"X-CSRFToken": csrf_token_admin or "", "Content-Type": "application/json"}

    # Step 2: Authenticate Identities
    res_a = session_a.post(f"{BASE_URL}/api/auth/login/", json={"username": "agent_load_0001", "password": "LoadTestPass123!"}, headers=headers_a)
    if res_a.status_code != 200:
        print(f"[FATAL FIXTURE ERROR] Agent A login failed: {res_a.status_code}", file=sys.stderr)
        return False

    res_b = session_b.post(f"{BASE_URL}/api/auth/login/", json={"username": "agent_load_0002", "password": "LoadTestPass123!"}, headers=headers_b)
    if res_b.status_code != 200:
        print(f"[FATAL FIXTURE ERROR] Agent B login failed: {res_b.status_code}", file=sys.stderr)
        return False

    res_admin = session_admin.post(f"{BASE_URL}/api/auth/login/", json={"username": "admin_staging", "password": "StagingAdminPass123!"}, headers=headers_admin)
    if res_admin.status_code != 200:
        print(f"[FATAL FIXTURE ERROR] Admin login failed: {res_admin.status_code}", file=sys.stderr)
        return False

    # Step 3: Verify Test Fixtures Exist
    tickets_b_res = session_b.get(f"{BASE_URL}/api/tickets/")
    tickets_b = tickets_b_res.json().get("results", [])
    if not tickets_b:
        print("[FATAL TEST-FIXTURE FAILURE] Agent B has NO assigned tickets in the database!", file=sys.stderr)
        print("Cannot verify isolation against an empty ticket set. Marking test FAILED.", file=sys.stderr)
        return False

    target_ticket_id = tickets_b[0]["id"]
    target_ticket_no = tickets_b[0]["ticket_no"]
    print(f"[*] Verified fixture: Agent B owns Ticket ID {target_ticket_id} ({target_ticket_no}).")

    tickets_a_res = session_a.get(f"{BASE_URL}/api/tickets/")
    tickets_a = tickets_a_res.json().get("results", [])
    if not tickets_a:
        print("[FATAL TEST-FIXTURE FAILURE] Agent A has NO assigned tickets in the database!", file=sys.stderr)
        return False

    own_ticket_id = tickets_a[0]["id"]
    print(f"[*] Verified fixture: Agent A owns Ticket ID {own_ticket_id}.")

    test_failures = []

    # Test 1: Agent A Cannot List Agent B's Ticket
    agent_a_ticket_ids = {t["id"] for t in tickets_a}
    if target_ticket_id in agent_a_ticket_ids:
        test_failures.append(f"Test 1 FAILED: Agent A's ticket listing leaked Agent B ticket {target_ticket_id}.")
    else:
        print("[PASS] Test 1: Agent A ticket list correctly scopes to own assigned tickets.")

    # Test 2: Agent A Cannot Retrieve Agent B's Ticket Detail
    res = session_a.get(f"{BASE_URL}/api/tickets/{target_ticket_id}/")
    if res.status_code not in (403, 404):
        test_failures.append(f"Test 2 FAILED: Agent A retrieved Agent B ticket detail! Status: {res.status_code}")
    else:
        print(f"[PASS] Test 2: Agent A denied detail view on Agent B ticket (Status: {res.status_code}).")

    # Test 3: Agent A Cannot Update Agent B's Ticket (PATCH)
    res = session_a.patch(f"{BASE_URL}/api/tickets/{target_ticket_id}/", json={"priority": "HIGH"}, headers=headers_a)
    if res.status_code not in (403, 404):
        test_failures.append(f"Test 3 FAILED: Agent A patched Agent B ticket! Status: {res.status_code}")
    else:
        print(f"[PASS] Test 3: Agent A denied update on Agent B ticket (Status: {res.status_code}).")

    # Test 4: Agent A Cannot Change Agent B's Ticket Status
    res = session_a.post(f"{BASE_URL}/api/tickets/{target_ticket_id}/change_status/", json={"status": "COMPLETED"}, headers=headers_a)
    if res.status_code not in (403, 404):
        test_failures.append(f"Test 4 FAILED: Agent A changed Agent B ticket status! Status: {res.status_code}")
    else:
        print(f"[PASS] Test 4: Agent A denied status change on Agent B ticket (Status: {res.status_code}).")

    # Test 5: Agent A Cannot Add Notes to Agent B's Ticket
    res = session_a.post(f"{BASE_URL}/api/tickets/{target_ticket_id}/notes/", json={"content": "Malicious injected note."}, headers=headers_a)
    if res.status_code not in (403, 404):
        test_failures.append(f"Test 5 FAILED: Agent A added note to Agent B ticket! Status: {res.status_code}")
    else:
        print(f"[PASS] Test 5: Agent A denied note creation on Agent B ticket (Status: {res.status_code}).")

    # Test 6: Agent A Cannot Reassign Agent B's Ticket
    res = session_a.patch(f"{BASE_URL}/api/tickets/{target_ticket_id}/", json={"assigned_to": 1}, headers=headers_a)
    if res.status_code not in (403, 404):
        test_failures.append(f"Test 6 FAILED: Agent A reassigned Agent B ticket! Status: {res.status_code}")
    else:
        print(f"[PASS] Test 6: Agent A denied reassigning Agent B ticket (Status: {res.status_code}).")

    # Test 7: Agent A CAN Access Own Ticket
    res = session_a.get(f"{BASE_URL}/api/tickets/{own_ticket_id}/")
    if res.status_code != 200:
        test_failures.append(f"Test 7 FAILED: Agent A could not access own ticket! Status: {res.status_code}")
    else:
        print(f"[PASS] Test 7: Agent A successfully accessed own ticket (Status: 200).")

    # Test 8: Admin CAN Access All Tickets
    res_b_admin = session_admin.get(f"{BASE_URL}/api/tickets/{target_ticket_id}/")
    res_a_admin = session_admin.get(f"{BASE_URL}/api/tickets/{own_ticket_id}/")
    if res_b_admin.status_code != 200 or res_a_admin.status_code != 200:
        test_failures.append(f"Test 8 FAILED: Admin was denied access to tickets! Statuses: {res_b_admin.status_code}, {res_a_admin.status_code}")
    else:
        print("[PASS] Test 8: Admin successfully accessed both Agent A and Agent B tickets (Status: 200).")

    # Summary
    if test_failures:
        print("\n[CRITICAL FAILURE] Authorization violations detected:")
        for fail in test_failures:
            print(f"  - {fail}", file=sys.stderr)
        return False

    print("\n[SUCCESS] All 8 cross-agent data isolation and RBAC checks PASSED.")
    return True

if __name__ == "__main__":
    success = run_cross_agent_isolation_suite()
    sys.exit(0 if success else 1)
```

---

## 4. Unified Authoritative Acceptance Matrix

This unified matrix provides the single source of truth across all load testing documents, explicitly distinguishing **Target**, **Warning**, and **Failure** thresholds, alongside graceful degradation and recovery expectations:

| Test Profile | Primary Objective | Metric | Target SLA (Green) | Warning SLA (Yellow) | Hard Failure Gate (Red) | Degradation / Recovery Expectation |
| :--- | :--- | :--- | :--- | :--- | :--- | :--- |
| **Test 1: Baseline**<br>(10 VUs) | Baseline latency with zero contention | p50 Read<br>p95 Read<br>Error Rate<br>CPU / RAM | $< 50\text{ ms}$<br>$< 150\text{ ms}$<br>$0.00\%$<br>$< 20\% / < 40\%$ | $50 - 100\text{ ms}$<br>$150 - 250\text{ ms}$<br>$0.01 - 0.05\%$<br>$20 - 35\%$ | $> 120\text{ ms}$<br>$> 300\text{ ms}$<br>$> 0.05\%$<br>$> 45\%$ | Zero dropped requests.<br>Instant recovery. |
| **Test 2: Normal Day**<br>(50 VUs) | Standard daily concurrent operations | p50 Read<br>p95 Read<br>Error Rate<br>CPU / RAM | $< 80\text{ ms}$<br>$< 250\text{ ms}$<br>$< 0.02\%$<br>$< 35\% / < 50\%$ | $80 - 150\text{ ms}$<br>$250 - 400\text{ ms}$<br>$0.02 - 0.05\%$<br>$35 - 50\%$ | $> 180\text{ ms}$<br>$> 500\text{ ms}$<br>$> 0.05\%$<br>$> 60\%$ | Zero dropped requests.<br>Instant recovery. |
| **Test 3: Busy Peak**<br>(100 VUs) | Morning peak activity surge | p50 Read<br>p95 Read<br>Error Rate<br>CPU / RAM | $< 120\text{ ms}$<br>$< 350\text{ ms}$<br>$< 0.05\%$<br>$< 50\% / < 60\%$ | $120 - 200\text{ ms}$<br>$350 - 550\text{ ms}$<br>$0.05 - 0.10\%$<br>$50 - 65\%$ | $> 250\text{ ms}$<br>$> 700\text{ ms}$<br>$> 0.10\%$<br>$> 75\%$ | Zero dropped requests.<br>DB pool $< 60\%$. |
| **Test 4: Heavy Peak**<br>(250 VUs) | Substantial concurrent agent load | p50 Read<br>p95 Read<br>Error Rate<br>DB Pool Util | $< 180\text{ ms}$<br>$< 500\text{ ms}$<br>$< 0.10\%$<br>$< 65\%$ | $180 - 280\text{ ms}$<br>$500 - 800\text{ ms}$<br>$0.10 - 0.25\%$<br>$65 - 75\%$ | $> 350\text{ ms}$<br>$> 1,000\text{ ms}$<br>$> 0.25\%$<br>$> 80\%$ | Celery lag $< 500\text{ ms}$.<br>Zero connection timeouts. |
| **Test 5: Target Concurrency**<br>(500 VUs) | Target production concurrency evaluation | p50 Read<br>p95 Read<br>p99 Read<br>Error Rate<br>CPU / RAM | $< 250\text{ ms}$<br>$< 750\text{ ms}$<br>$< 1,500\text{ ms}$<br>$< 0.20\%$<br>$< 70\% / < 75\%$ | $250 - 400\text{ ms}$<br>$750 - 1,200\text{ ms}$<br>$1,500 - 2,500\text{ ms}$<br>$0.20 - 0.50\%$<br>$70 - 80\%$ | $> 500\text{ ms}$<br>$> 1,500\text{ ms}$<br>$> 3,000\text{ ms}$<br>$> 0.50\%$<br>$> 85\%$ | Zero OOM restarts.<br>Celery queue $< 2,000$.<br>Full recovery in $< 30\text{ s}$. |
| **Test 6: Extreme Stress**<br>(1,000 VUs) | Saturation cliff and recovery testing | p50 Read<br>p95 Read<br>Error Rate<br>System State | $< 450\text{ ms}$<br>$< 1,500\text{ ms}$<br>$< 0.50\%$<br>Degraded OK | $450 - 800\text{ ms}$<br>$1,500 - 2,800\text{ ms}$<br>$0.50 - 1.00\%$<br>Rate limiting active | $> 1,000\text{ ms}$<br>$> 4,000\text{ ms}$<br>$> 1.00\%$ 5xx<br>Server crash | Rate limiting (429) active.<br>Zero 500 crashes.<br>Latency recovers in $< 60\text{ s}$. |
| **Test 7: Fixed Ticket Ingestion**<br>(100 Tickets/Min Arrival-Rate) | Peak-burst ticket creation ingestion | Creations Achieved<br>Sequence Collisions<br>Dropped Iterations<br>Write p95 | Exactly $100\text{/min} \pm 2\%$<br>$0$<br>$0$<br>$< 400\text{ ms}$ | $95 - 98\text{/min}$<br>$0$<br>$0$<br>$400 - 700\text{ ms}$ | $< 95\text{/min}$<br>$\ge 1$<br>$\ge 1$<br>$> 1,000\text{ ms}$ | All 100 tickets created.<br>Activities & notes linked.<br>Sequence strictly monotonic. |
| **Test 8: 8-Hour Soak**<br>(200 VUs Continuous) | Memory leaks, pool exhaustion, table bloat | Memory Drift<br>Cumulative Error<br>Hour 8 vs Hour 1 p95<br>DB Bloat | $< 10\%$ drift<br>$< 0.05\%$<br>$< 15\%$ delta<br>Autovacuum OK | $10 - 20\%$ drift<br>$0.05 - 0.10\%$<br>$15 - 25\%$ delta<br>Bloat $10 - 15\%$ | $> 25\%$ drift or OOM<br>$> 0.10\%$<br>$> 30\%$ delta<br>Index bloat $> 20\%$ | Gunicorn workers stable.<br>Redis memory $< 150\text{ MB}$.<br>No connection pool exhaustion. |

---

## 5. Daily Throughput Clarification & Ingestion Sizing

To prevent architectural ambiguity regarding throughput calculations:

1. **Daily Average Ingestion (10,000 Tickets/Day):**
   $$\text{Daily Average Rate} = \frac{10,000\text{ tickets}}{24\text{ hours} \times 60\text{ minutes}} = 6.94\text{ tickets/minute} \approx 0.116\text{ tickets/second}$$
   - Over an 8-hour business operating day:
     $$\text{Business Hours Rate} = \frac{10,000\text{ tickets}}{8\text{ hours} \times 3,600\text{ seconds}} = 0.347\text{ tickets/second} \approx 20.83\text{ tickets/minute}$$

2. **Peak Capacity Ingestion Test (Test 7 - 100 Tickets/Minute):**
   - 100 tickets/minute ($1.67\text{ tickets/second}$) represents a **$14.4\times$ surge over the daily average** (and nearly $5\times$ the business-hours average).
   - Test 7 tests the system's ability to absorb marketing campaigns, catastrophe claim surges, or partner batch webhooks without database locking or sequence contention.

---

## 6. Formal Engineering Sign-Off Checklist & Acceptance Certificate

```
┌────────────────────────────────────────────────────────────────────────┐
│             INSURANCE CRM PRODUCTION SCALABILITY ACCEPTANCE            │
│                     FORMAL ENGINEERING SIGN-OFF                        │
└────────────────────────────────────────────────────────────────────────┘

Staging Cluster Target:  https://staging-api.crm.internal
PostgreSQL Version:      PostgreSQL 16.2 on AWS RDS (db.m6i.xlarge)
Dataset Verification:    500,000 Clients | 1,000,000 Policies | 100,000 Tickets
Load Generator Host:     Distributed k6 Cluster (3 x c6i.large instances)

[ ] 1. ENVIRONMENT VERIFICATION
    [ ] Tested strictly against Staging with ZERO real PII.
    [ ] Outbound SMTP and WhatsApp endpoints verified fully mocked.

[ ] 2. PERFORMANCE METRIC THRESHOLDS
    [ ] Test 1 (10 VUs) passed all latency & error gates.
    [ ] Test 2 (50 VUs) passed all latency & error gates.
    [ ] Test 3 (100 VUs) passed all latency & error gates.
    [ ] Test 4 (250 VUs) passed all latency & error gates.
    [ ] Test 5 (500 VUs - Target Scale) passed all latency & error gates.
    [ ] Test 6 (1,000 VUs - Stress) showed no unhandled 500 crashes and recovered in < 60s.
    [ ] Test 7 (100 Tickets/Min Arrival-Rate) achieved 0 dropped iterations and 0 sequence collisions.
    [ ] Test 8 (8-Hour Soak) demonstrated zero memory leaks and stable DB connection pooling.

[ ] 3. DATA INTEGRITY & AUTHORIZATION AUDIT
    [ ] Automated SQL audit suite executed: ZERO duplicate ticket numbers.
    [ ] Zero orphan records detected across Tickets, Policies, Activities, and Notes.
    [ ] Zero duplicate status activity records.
    [ ] Cross-agent data isolation verified: Agent A denied access to Agent B's tickets across all 8 endpoints.

[ ] 4. INFRASTRUCTURE & RESOURCE STABILITY
    [ ] CPU utilization remained within limits (< 75% at 500 VUs).
    [ ] Memory utilization remained stable with no OOM events.
    [ ] Database connection pool remained below 80% saturation.
    [ ] Celery / Redis queue latency remained < 1,000ms.

==========================================================================
FINAL APPROVAL STATUS:  [  ] APPROVED FOR PRODUCTION ROLLOUT
                        [  ] REJECTED - REMEDIATION REQUIRED
==========================================================================

Lead QA Engineer:          ____________________  Date: ______________
Senior Software Architect: ____________________  Date: ______________
Database Engineer:         ____________________  Date: ______________
```
