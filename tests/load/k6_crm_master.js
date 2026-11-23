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
  'http://localhost:8000',
  'http://127.0.0.1:8000',
];

const TARGET_URL = __ENV.TARGET_URL;
if (!TARGET_URL || !APPROVED_TARGET_HOSTS.some(host => TARGET_URL.startsWith(host))) {
  throw new Error(`[FATAL] TARGET_URL '${TARGET_URL}' is missing or not in approved staging allowlist: ${JSON.stringify(APPROVED_TARGET_HOSTS)}`);
}

const DEFAULT_PASSWORD = __ENV.LOAD_AGENT_PASSWORD || 'LoadTestPass123!';

// Distributed Execution & Identity Partitioning Safeguards
const IS_DISTRIBUTED = __ENV.DISTRIBUTED === 'true' || __ENV.DISTRIBUTED_EXECUTION === 'true' || (__ENV.TOTAL_NODES && parseInt(__ENV.TOTAL_NODES, 10) > 1);
const TOTAL_NODES = parseInt(__ENV.TOTAL_NODES || '4', 10);
const rawNodeIndex = __ENV.NODE_INDEX;

if (IS_DISTRIBUTED && (rawNodeIndex === undefined || rawNodeIndex === null || String(rawNodeIndex).trim() === '')) {
  throw new Error(`[FATAL] NODE_INDEX is mandatory in distributed execution mode (TOTAL_NODES=${TOTAL_NODES}). Each generator must be explicitly assigned a unique NODE_INDEX (0 to ${TOTAL_NODES - 1}).`);
}

const NODE_INDEX = parseInt(rawNodeIndex || '0', 10);
if (isNaN(NODE_INDEX) || NODE_INDEX < 0 || (IS_DISTRIBUTED && NODE_INDEX >= TOTAL_NODES)) {
  throw new Error(`[FATAL] Invalid NODE_INDEX '${rawNodeIndex}'. In distributed mode with ${TOTAL_NODES} nodes, NODE_INDEX must be an integer between 0 and ${TOTAL_NODES - 1}.`);
}

const VUS_PER_NODE = parseInt(__ENV.VUS_PER_NODE || '250', 10);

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
