// Test 8: 8-Hour Soak & Memory Drift Test (200 Virtual Users Continuous)
export const options = {
  scenarios: {
    soak_endurance: {
      executor: 'constant-vus',
      vus: 200,
      duration: '8h',
    },
  },
  thresholds: {
    'http_req_duration{status:200}': ['p(95)<600'],
    'crm_error_rate': ['rate<0.001'],
  },
};
