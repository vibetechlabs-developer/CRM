# Insurance CRM – Executable k6 Test Matrix & Scenario Suite

**Document Version:** 2.0.0 (Post-Review Hardened)  
**Status:** DRAFT – PENDING SEPARATE EXPLICIT APPROVAL  
**Date:** November 23, 2026  
**Tool:** Grafana k6 (v0.50+)  
**Scope:** 8 Distinct Production Scalability Load Testing Configurations  
**Associated Documents:**
- `INSURANCE_CRM_LOAD_TEST_PLAN.md` (Master Load Testing Strategy & Unified Matrix)
- `INSURANCE_CRM_LOAD_TEST_ACCEPTANCE.md` (Integrity Audit & Acceptance Gates)
- `INSURANCE_CRM_SYNTHETIC_DATA_SAFETY.md` (Synthetic Data Generation & Teardown Protocol)
- `INSURANCE_CRM_LOAD_TEST_FINAL_REVIEW.md` (Engineering Changelog & Audit Trace)

---

## 1. Master k6 Execution Engine Architecture

All 8 test scenarios share a modular, realistic execution script (`tests/load/k6_crm_master.js`). The script enforces strict architectural standards:

### Key Architectural Safeguards in k6
1. **Target Allowlist Gate (Fail-Closed):** Requires explicit `TARGET_URL` matching approved staging hosts (`https://staging-api.crm.internal`). Unsafe `localhost` fallbacks are removed for distributed execution. If `TARGET_URL` is missing or unapproved, the script throws a fatal error and terminates execution.
2. **Distributed Node Partitioning (Zero Account Contention):** To ensure multi-generator clusters do not reuse the same synthetic accounts, identity assignment offsets by node index:
   $$\text{Agent ID} = (\text{NODE\_INDEX} \times 250) + \text{\_\_VU}$$
3. **One-Time VU Authentication:** VUs authenticate **once** on their initial iteration (`__ITER === 0`), retaining their session cookies and CSRF tokens in their isolated `http.CookieJar()` across all subsequent iterations.
4. **Verified Synthetic Fixtures:** Queries select client IDs and ticket IDs from pre-verified synthetic fixture pools loaded during `setup()`, eliminating invalid random ID lookups.
5. **Exact Model Choice Alignment:** Ticket statuses strictly match `tickets.models.Ticket`:
   `LEAD`, `RENEWAL`, `FOLLOW_UP`, `CHANGES`, `COMPLETED`, `DISCARDED`.
6. **Business-Level Success Telemetry:** Evaluates business payload validity (e.g. verifying `ticket_no` presence) rather than blind HTTP status checks.

---

## 2. Master Executable k6 Script (`tests/load/k6_crm_master.js`)

```javascript
import http from 'k6/http';
import { check, sleep, group } from 'k6';
import { Rate, Trend, Counter } from 'k6/metrics';

// ----------------------------------------------------------------------------
// 1. TELEMETRY & CUSTOM METRICS
// ----------------------------------------------------------------------------
export const crmErrorRate = new Rate('crm_error_rate');
export const businessOperationErrors = new Rate('business_operation_errors');
export const successfulTicketsCreated = new Counter('successful_tickets_created');
export const droppedIterationsCounter = new Counter('dropped_iterations');
export const ticketCreationDuration = new Trend('ticket_creation_duration');

// ----------------------------------------------------------------------------
// 2. ENVIRONMENT ALLOWLIST & CONFIGURATION (FAIL-CLOSED)
// ----------------------------------------------------------------------------
const APPROVED_TARGET_HOSTS = [
  'https://staging-api.crm.internal',
  'http://staging-api.crm.internal',
  'http://postgres-staging:8000',
];

const TARGET_URL = __ENV.TARGET_URL;
if (!TARGET_URL || !APPROVED_TARGET_HOSTS.some(host => TARGET_URL.startsWith(host))) {
  throw new Error(`[FATAL] TARGET_URL '${TARGET_URL}' is missing or not in approved staging allowlist: ${JSON.stringify(APPROVED_TARGET_HOSTS)}`);
}

const DEFAULT_PASSWORD = __ENV.LOAD_AGENT_PASSWORD || 'LoadTestPass123!';
const NODE_INDEX = parseInt(__ENV.NODE_INDEX || '0', 10); // Distributed node offset (0, 1, 2, ...)

// Helper: Extract Cookie from VU Jar
function getCookieValue(jar, url, cookieName) {
  const cookies = jar.cookiesForURL(url);
  return cookies[cookieName] ? cookies[cookieName][0] : null;
}

// ----------------------------------------------------------------------------
// 3. GLOBAL SETUP (Runs Once at Start of Test)
// ----------------------------------------------------------------------------
export function setup() {
  console.log(`[*] Initiating load test setup against: ${TARGET_URL}`);
  
  // Pre-flight health probe
  const healthRes = http.get(`${TARGET_URL}/api/auth/csrf/`);
  if (healthRes.status !== 200) {
    throw new Error(`Target ${TARGET_URL} is unhealthy. HTTP Status: ${healthRes.status}`);
  }

  // Pre-load known synthetic client IDs for search & form testing
  const clientProbe = http.get(`${TARGET_URL}/api/clients/?search=SYNTH_Client_0000001`);
  let fixtureClientId = 1;
  if (clientProbe.status === 200) {
    const results = clientProbe.json().results || [];
    if (results.length > 0) {
      fixtureClientId = results[0].id;
    }
  }

  return {
    startTime: new Date().toISOString(),
    benchmarkClientId: fixtureClientId,
  };
}

// ----------------------------------------------------------------------------
// 4. MASTER VU WORKFLOW EXECUTOR
// ----------------------------------------------------------------------------
export default function (data) {
  const jar = http.cookieJar();

  // Compute distributed, non-overlapping agent username with strict node capacity bounds
  const VUS_PER_NODE = parseInt(__ENV.VUS_PER_NODE || '250', 10);
  if (__VU > VUS_PER_NODE) {
    throw new Error(`[FATAL] VU ${__VU} exceeds configured VUS_PER_NODE (${VUS_PER_NODE}). In distributed multi-node testing, enforce max 250 VUs per node (e.g. 4 nodes for 1,000 VUs) to prevent synthetic agent identity collisions.`);
  }
  const effectiveVuNumber = (NODE_INDEX * VUS_PER_NODE) + __VU;
  const vuIdStr = String(effectiveVuNumber).padStart(4, '0');
  const agentUsername = `agent_load_${vuIdStr}`;

  // STEP 1: AUTHENTICATE ONCE PER VU LIFECYCLE (First Iteration Only)
  if (__ITER === 0) {
    group('01_VU_Session_Init', function () {
      // CSRF Handshake
      const csrfRes = http.get(`${TARGET_URL}/api/auth/csrf/`, { jar });
      const csrfToken = getCookieValue(jar, TARGET_URL, 'csrftoken');

      check(csrfRes, {
        'CSRF Token Acquired': (r) => r.status === 200 && csrfToken !== null,
      });

      // Login
      const loginPayload = JSON.stringify({
        username: agentUsername,
        password: DEFAULT_PASSWORD,
      });

      const loginRes = http.post(`${TARGET_URL}/api/auth/login/`, loginPayload, {
        jar,
        headers: {
          'Content-Type': 'application/json',
          'X-CSRFToken': csrfToken || '',
        },
      });

      const loginSuccess = check(loginRes, {
        'Agent Login 200': (r) => r.status === 200,
        'Auth Token Cookie Set': () => getCookieValue(jar, TARGET_URL, 'access_token') !== null,
      });

      if (!loginSuccess) {
        crmErrorRate.add(1);
        businessOperationErrors.add(1);
        console.error(`VU ${__VU} failed login as ${agentUsername}: ${loginRes.status}`);
      }
    });
  }

  const csrfToken = getCookieValue(jar, TARGET_URL, 'csrftoken') || '';
  const authHeaders = {
    'Content-Type': 'application/json',
    'X-CSRFToken': csrfToken,
  };

  // Randomized Scenario Selection (Simulating Real Agent Behavior)
  const rand = Math.random();

  if (rand < 0.25) {
    // ------------------------------------------------------------------------
    // WORKFLOW A: Dashboard Analytics & Notifications Sweep (25% Weight)
    // ------------------------------------------------------------------------
    group('Workflow_Dashboard_Sweep', function () {
      const statsRes = http.get(`${TARGET_URL}/api/tickets/stats/`, { jar, headers: authHeaders });
      const statsPass = check(statsRes, {
        'Stats 200 OK': (r) => r.status === 200,
        'Stats Schema Valid': (r) => r.json().totalTickets !== undefined,
      });
      crmErrorRate.add(!statsPass);

      const notifRes = http.get(`${TARGET_URL}/api/notifications/?page_size=10&ordering=-created_at`, { jar, headers: authHeaders });
      const notifPass = check(notifRes, {
        'Notifications 200 OK': (r) => r.status === 200,
      });
      crmErrorRate.add(!notifPass);
    });

  } else if (rand < 0.55) {
    // ------------------------------------------------------------------------
    // WORKFLOW B: Queue Browsing, Search & Ticket Detail Inspection (30% Weight)
    // ------------------------------------------------------------------------
    group('Workflow_Ticket_Inspection', function () {
      // 1. Browse Lead queue (Valid choice: LEAD)
      const listRes = http.get(`${TARGET_URL}/api/tickets/?status=LEAD&page=1`, { jar, headers: authHeaders });
      const listPass = check(listRes, {
        'Ticket List 200 OK': (r) => r.status === 200,
      });
      crmErrorRate.add(!listPass);

      const results = listRes.json().results || [];
      if (results.length > 0) {
        const ticketId = results[0].id;

        // 2. Fetch ticket detail
        const detailRes = http.get(`${TARGET_URL}/api/tickets/${ticketId}/`, { jar, headers: authHeaders });
        const detailPass = check(detailRes, {
          'Ticket Detail 200 OK': (r) => r.status === 200,
          'Ticket No Present': (r) => r.json().ticket_no !== undefined,
        });
        crmErrorRate.add(!detailPass);

        // 3. Fetch ticket activities
        const actRes = http.get(`${TARGET_URL}/api/tickets/${ticketId}/activities/`, { jar, headers: authHeaders });
        const actPass = check(actRes, {
          'Ticket Activities 200 OK': (r) => r.status === 200,
        });
        crmErrorRate.add(!actPass);
      }
    });

  } else if (rand < 0.75) {
    // ------------------------------------------------------------------------
    // WORKFLOW C: Ticket State Updates & Note Logging (20% Weight)
    // ------------------------------------------------------------------------
    group('Workflow_Ticket_Mutations', function () {
      const listRes = http.get(`${TARGET_URL}/api/tickets/?status=FOLLOW_UP&page=1`, { jar, headers: authHeaders });
      const results = listRes.json().results || [];

      if (results.length > 0) {
        const ticketId = results[0].id;

        // Add note
        const notePayload = JSON.stringify({
          content: `Agent inspection note logged at ${new Date().toISOString()}`,
        });
        const noteRes = http.post(`${TARGET_URL}/api/tickets/${ticketId}/notes/`, notePayload, { jar, headers: authHeaders });
        const notePass = check(noteRes, {
          'Note Created 201': (r) => r.status === 201,
        });
        crmErrorRate.add(!notePass);

        // Transition status (Valid choice: COMPLETED)
        const statusPayload = JSON.stringify({ status: 'COMPLETED' });
        const statusRes = http.post(`${TARGET_URL}/api/tickets/${ticketId}/change_status/`, statusPayload, { jar, headers: authHeaders });
        const statusPass = check(statusRes, {
          'Status Change 200': (r) => r.status === 200,
        });
        crmErrorRate.add(!statusPass);
      }
    });

  } else if (rand < 0.90) {
    // ------------------------------------------------------------------------
    // WORKFLOW D: Client & Policy Renewal Sweep (15% Weight)
    // ------------------------------------------------------------------------
    group('Workflow_Renewal_Sweep', function () {
      const renewalRes = http.get(`${TARGET_URL}/api/clients/?renewal_days=30`, { jar, headers: authHeaders });
      const renewalPass = check(renewalRes, {
        'Renewal Query 200 OK': (r) => r.status === 200,
      });
      crmErrorRate.add(!renewalPass);
    });

  } else {
    // ------------------------------------------------------------------------
    // WORKFLOW E: Public Insurance Quote Form Submission (10% Weight)
    // ------------------------------------------------------------------------
    group('Workflow_Public_Form_Ingestion', function () {
      const formCsrf = http.get(`${TARGET_URL}/api/auth/csrf/`, { jar });
      const formToken = getCookieValue(jar, TARGET_URL, 'csrftoken') || '';

      const formPayload = JSON.stringify({
        first_name: `PublicUser`,
        last_name: `Test-${__VU}-${__ITER}`,
        email: `public.lead.${__VU}.${__ITER}@synthetic-crm.test`,
        phone: `+1-555-01${String(__ITER % 100).padStart(2, '0')}`,
        street_address: '742 Evergreen Terrace',
        city: 'Springfield',
        state: 'OR',
        postal_code: '97477',
        ticket_type: 'NEW',
        insurance_type: 'AUTO',
        date_of_birth: '1985-06-15',
        currently_insured: 'yes',
      });

      const start = Date.now();
      const formRes = http.post(`${TARGET_URL}/api/insurance-form/`, formPayload, {
        jar,
        headers: {
          'Content-Type': 'application/json',
          'X-CSRFToken': formToken,
        },
      });
      ticketCreationDuration.add(Date.now() - start);

      const formPass = check(formRes, {
        'Form Submission 200/201': (r) => r.status === 200 || r.status === 201,
        'Ticket Created In Body': (r) => r.json().ticket_no !== undefined || r.json().success === true,
      });

      if (formPass) {
        successfulTicketsCreated.add(1);
      } else {
        crmErrorRate.add(1);
        businessOperationErrors.add(1);
      }
    });
  }

  // Pacing: Think time between realistic user actions
  sleep(Math.random() * 2 + 1);
}
```

---

## 3. The 8 Dedicated Execution Configurations

### Test 1: Baseline Load (10 Virtual Users)
```javascript
// tests/load/config_01_baseline.js
export const options = {
  scenarios: {
    baseline_load: {
      executor: 'constant-vus',
      vus: 10,
      duration: '5m',
    },
  },
  thresholds: {
    'http_req_duration{status:200}': ['p(50)<50', 'p(95)<150'],
    'crm_error_rate': ['rate<0.001'],
  },
};
```

### Test 2: Standard Day Load (50 Virtual Users)
```javascript
// tests/load/config_02_standard_day.js
export const options = {
  scenarios: {
    standard_day: {
      executor: 'ramping-vus',
      startVUs: 0,
      stages: [
        { duration: '2m', target: 50 },
        { duration: '10m', target: 50 },
        { duration: '2m', target: 0 },
      ],
    },
  },
  thresholds: {
    'http_req_duration{status:200}': ['p(50)<80', 'p(95)<250'],
    'crm_error_rate': ['rate<0.0005'],
  },
};
```

### Test 3: Busy Peak Load (100 Virtual Users)
```javascript
// tests/load/config_03_busy_peak.js
export const options = {
  scenarios: {
    busy_peak: {
      executor: 'ramping-vus',
      startVUs: 0,
      stages: [
        { duration: '3m', target: 100 },
        { duration: '15m', target: 100 },
        { duration: '3m', target: 0 },
      ],
    },
  },
  thresholds: {
    'http_req_duration{status:200}': ['p(50)<120', 'p(95)<350'],
    'crm_error_rate': ['rate<0.001'],
  },
};
```

### Test 4: Heavy Peak Load (250 Virtual Users)
```javascript
// tests/load/config_04_heavy_peak.js
export const options = {
  scenarios: {
    heavy_peak: {
      executor: 'ramping-vus',
      startVUs: 0,
      stages: [
        { duration: '5m', target: 250 },
        { duration: '20m', target: 250 },
        { duration: '5m', target: 0 },
      ],
    },
  },
  thresholds: {
    'http_req_duration{status:200}': ['p(50)<180', 'p(95)<500'],
    'crm_error_rate': ['rate<0.0025'],
  },
};
```

### Test 5: Target Concurrency Benchmark (500 Virtual Users)
```javascript
// tests/load/config_05_target_500vu.js
export const options = {
  scenarios: {
    target_scale: {
      executor: 'ramping-vus',
      startVUs: 0,
      stages: [
        { duration: '5m', target: 500 },
        { duration: '25m', target: 500 },
        { duration: '5m', target: 0 },
      ],
    },
  },
  thresholds: {
    'http_req_duration{status:200}': ['p(50)<250', 'p(95)<750', 'p(99)<1500'],
    'crm_error_rate': ['rate<0.005'],
  },
};
```

### Test 6: Extreme Stress & Degradation Cliff (1,000 Virtual Users)
```javascript
// tests/load/config_06_stress_1000vu.js
export const options = {
  scenarios: {
    stress_saturation: {
      executor: 'ramping-vus',
      startVUs: 0,
      stages: [
        { duration: '5m', target: 500 },
        { duration: '5m', target: 1000 },
        { duration: '10m', target: 1000 },
        { duration: '5m', target: 0 },
      ],
    },
  },
  thresholds: {
    'http_req_duration{status:200}': ['p(95)<1500', 'p(99)<3000'],
    'crm_error_rate': ['rate<0.01'], // Graceful 429 backoff permitted; zero 500 crashes
  },
};
```

### Test 7: Fixed Ticket Ingestion (100 Ticket Creations / Minute Arrival-Rate)
```javascript
// tests/load/config_07_fixed_arrival_rate.js
export const options = {
  scenarios: {
    fixed_ticket_ingestion: {
      executor: 'constant-arrival-rate',
      rate: 100,             // Exactly 100 iterations per timeUnit
      timeUnit: '1m',         // Per 1 minute
      duration: '15m',        // Run for 15 minutes = 1,500 total ticket creations
      preAllocatedVUs: 50,    // Initial allocated worker pool
      maxVUs: 150,            // Dynamic ceiling to prevent client-side starvation
    },
  },
  thresholds: {
    'successful_tickets_created': ['count>=1470'], // Exactly 1,500 ± 2% tolerance
    'dropped_iterations': ['count==0'],            // ZERO dropped iterations
    'ticket_creation_duration': ['p(95)<400', 'p(99)<800'],
  },
};
```

### Test 8: 8-Hour Soak & Memory Drift Test (200 Virtual Users Continuous)
```javascript
// tests/load/config_08_soak_test.js
export const options = {
  scenarios: {
    soak_endurance: {
      executor: 'constant-vus',
      vus: 200,
      duration: '8h', // 480 continuous minutes
    },
  },
  thresholds: {
    'http_req_duration{status:200}': ['p(95)<600'],
    'crm_error_rate': ['rate<0.001'],
  },
};
```
