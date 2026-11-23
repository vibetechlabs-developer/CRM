// Test 3: Busy Peak Load (100 Virtual Users)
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
