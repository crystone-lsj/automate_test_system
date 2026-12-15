import { randomUUID } from 'node:crypto';

// Only semantic actions cross this boundary. Never serialize WebDriver payloads or fixtures.
export function recorder({ platform, caseId, source }) {
  const header = { version: 2, platform, caseId, source, runId: randomUUID(), recordedAt: new Date().toISOString() };
  const steps = [];
  const events = [];
  return {
    events,
    snapshot: () => ({ ...header, steps: structuredClone(steps) }),
    async perform(action, run, describe) {
      const started = performance.now();
      const event = { action, passed: false };
      events.push(event);
      try {
        const result = await run();
        const step = describe(result);
        if (step) steps.push({ action, ...step });
        event.passed = true;
        return result;
      } finally { event.ms = Math.round(performance.now() - started); }
    },
  };
}
