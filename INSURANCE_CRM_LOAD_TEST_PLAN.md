# Insurance CRM – Scalability Load & Stress Testing Plan

**Document Version:** 2.1.0 (Post-Review Hardened & Unified)  
**Status:** DRAFT – PENDING SEPARATE EXPLICIT APPROVAL  
**Date:** November 23, 2026  
**Load Test Frameworks:** Grafana k6 (v0.50+) Distributed Cluster  
**Target Evaluation Scale:** 10 to 1,000 Concurrent Virtual Users, 100 Ticket Creations/Minute, 8-Hour Soak Testing  
**Pre-requisite Staging Volume:** 100,000 Tickets, 500,000 Clients, 1,000,000 Policies  
**Associated Documents:**
- `INSURANCE_CRM_K6_TEST_MATRIX.md` (Executable Test Scripts & Configs)
- `INSURANCE_CRM_SYNTHETIC_DATA_SAFETY.md` (PII Protection & Teardown Protocol)
- `INSURANCE_CRM_LOAD_TEST_ACCEPTANCE.md` (Data Integrity Audit Queries & Authoritative Unified Matrix)
- `INSURANCE_CRM_LOAD_TEST_FINAL_REVIEW.md` (Engineering Changelog & Audit Trace)

---

## 1. Safety Guardrails & Environment Isolation

### 1.1 Strict Environment Allowlisting
1. **Never Execute Against Production:** Testing is strictly prohibited against any production environment, production domain, or database containing live customer records.
2. **Environment Validation Gate:** Load testing scripts enforce pre-flight assertions:
   - `DJANGO_ENV` must explicitly equal `"staging"` or `"loadtest"`.
   - `TARGET_URL` must match approved staging domains (`https://staging-api.crm.internal`).
   - Any script execution against production will terminate with a fatal `sys.exit(1)`.
3. **Network Quarantine for Outbound Notifications:**
   - In-flight testing must NEVER connect to external APIs (`smtp.gmail.com` or `graph.facebook.com`).
   - Configure Django `EMAIL_BACKEND = 'django.core.mail.backends.locmem.EmailBackend'`.
   - Route outbound WhatsApp HTTP requests to a local mock loopback responder returning HTTP 200 `{"messages": [{"id": "mock_wamid"}]}` in < 5ms.

---

## 2. Authentication Architecture & VU Session Isolation

### 2.1 Dedicated Synthetic User Pool & Distributed Partitioning
In load testing, sharing a single authentication token or session across hundreds of Virtual Users (VUs) invalidates concurrency results and triggers false rate-limiting locks.

1. **Pre-Provisioned Synthetic Agent Accounts:**
   - 1,000 independent agent accounts (`agent_load_0001` through `agent_load_1000`) pre-seeded in the staging database.
   - For distributed multi-generator clusters, account index offsets by `(NODE_INDEX * 250) + __VU` to eliminate identity collisions.
2. **Per-VU Independent Cookie Jar:**
   - In k6, every VU ($VU_1 \dots VU_N$) maintains its own independent `http.CookieJar()`.
   - Each VU authenticates **once** on iteration zero (`__ITER === 0`), storing its session cookies and access token for subsequent iterations.
3. **Automated CSRF Handshake Integration:**
   - Authenticated POST/PATCH/DELETE endpoints enforce Django's CSRF protection.
   - At initialization, each VU calls `GET /api/auth/csrf/` to seed the `csrftoken` cookie.
   - Subsequent state-mutating requests extract `csrftoken` from the VU's cookie jar and inject header:
     `X-CSRFToken: <token_value>`.

---

## 3. Realistic Business Workflows (Verified Against Codebase)

Synthetic users simulate the core business workflows of the Insurance CRM against actual Django routes and models:

```
┌─────────────────────────────────────────────────────────────────────────────────┐
│                    REALISTIC AGENT & CLIENT WORKFLOWS                           │
└─────────────────────────────────────────────────────────────────────────────────┘
   [Agent VU Init] ──▶ GET /api/auth/csrf/ + POST /api/auth/login/ (Iteration 0 Only)
          │
          ├─▶ 1. Dashboard View: GET /api/tickets/stats/
          ├─▶ 2. Unread Poll: GET /api/notifications/?page_size=10&ordering=-created_at
          ├─▶ 3. Browse Tickets: GET /api/tickets/?status=LEAD&page=1
          ├─▶ 4. Client Search: GET /api/clients/?search=SYNTH_Client_0000001
          ├─▶ 5. View Ticket Details: GET /api/tickets/{id}/
          ├─▶ 6. View Activities: GET /api/tickets/{id}/activities/
          ├─▶ 7. Add Agent Note: POST /api/tickets/{id}/notes/
          ├─▶ 8. Update Ticket Status: POST /api/tickets/{id}/change_status/
          └─▶ 9. Policy Renewal Query: GET /api/clients/?renewal_days=30

   [Public Customer Form Submission Flow] (Unauthenticated)
          │
          └─▶ 10. Quote Request: POST /api/insurance-form/ (Auto/Home Insurance)
```

---

## 4. Throughput Testing Methodology & Ingestion Sizing

### 4.1 Daily Throughput Clarification
To establish clear architectural sizing:
- **Daily Target Volume:** 10,000 tickets/day
- **Averaged Over 24 Hours:**
  $$\frac{10,000\text{ tickets}}{1,440\text{ minutes}} = 6.94\text{ tickets/minute} \approx 0.116\text{ tickets/second}$$
- **Averaged Over 8 Business Hours:**
  $$\frac{10,000\text{ tickets}}{28,800\text{ seconds}} = 0.347\text{ tickets/second} \approx 20.83\text{ tickets/minute}$$

### 4.2 Peak Ingestion Capacity Test (Test 7 - 100 Tickets/Minute)
- 100 tickets/minute ($1.67\text{ submissions/second}$) represents a **$14.4\times$ surge** over the 24-hour daily baseline.
- **Executor:** k6 `constant-arrival-rate` with `preAllocatedVUs: 50` and `maxVUs: 150`.
- **Pass Criteria:** Exactly $100\text{ tickets/min} \pm 2\%$ successfully created with zero duplicate ticket numbers and zero dropped iterations.

### 4.3 Virtual Users vs. Request Rate
- In closed-model concurrency testing (`ramping-vus`), virtual users wait for server responses; concurrency ($VU$) does not guarantee a fixed request rate ($RPS$).
- In open-model testing (`constant-arrival-rate`), the generator fires at a constant rate regardless of server latency.
- Both metrics are measured and reported separately.

---

## 5. Authoritative Unified Acceptance Matrix

The following unified matrix is authoritative across all load testing documents:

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

## 6. Probes & Telemetry Architecture

- **Generator CPU/RAM Sentinel:** k6 generator host CPU must remain $< 75\%$. If generator saturates, results are flagged as invalid due to client-side throttling.
- **PgBouncer Metrics:** Monitored via `SHOW POOLS;`. Must not exhaust `default_pool_size`.
- **Redis Queue Depth:** Monitored via `LLEN celery`. Queue must drain within 30 seconds of burst completion.
- **Database Index & Bloat Telemetry:** Monitored via `pg_stat_user_tables` and `pg_statio_user_indexes`.
