// Test 2: Standard Day Load (50 Virtual Users)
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
