// Test 5: Target Concurrency Benchmark (500 Virtual Users)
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
