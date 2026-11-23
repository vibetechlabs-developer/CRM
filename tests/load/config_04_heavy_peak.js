// Test 4: Heavy Peak Load (250 Virtual Users)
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
