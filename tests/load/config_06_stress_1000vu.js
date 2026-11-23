// Test 6: Extreme Stress & Degradation Cliff (1,000 Virtual Users)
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
    'crm_error_rate': ['rate<0.01'],
  },
};
