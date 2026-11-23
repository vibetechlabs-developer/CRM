// Test 1: Baseline Load (10 Virtual Users)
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
