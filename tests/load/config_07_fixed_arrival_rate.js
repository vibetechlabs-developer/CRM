// Test 7: Fixed Ticket Ingestion (100 Ticket Creations / Minute Arrival-Rate)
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
    'successful_tickets_created': ['count>=1470'],
    'dropped_iterations': ['count==0'],
    'ticket_creation_duration': ['p(95)<400', 'p(99)<800'],
  },
};
