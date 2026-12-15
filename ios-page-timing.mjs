const defaultPageTimeoutMs = 45_000;

export function createPageTiming(clock = () => performance.now()) {
  let pages = [];
  let current;
  let step;

  function begin(title, { timeout = defaultPageTimeoutMs, expected = '' } = {}) {
    const now = clock();
    if (current) current.finished = now;
    current = { title, expected, started: now, timeout, commands: {}, steps: [] };
    pages.push(current);
    step = undefined;
  }

  function stage(label, expected) {
    if (!current) return;
    if (step?.label !== label) {
      const now = clock();
      if (step) step.finished = now;
      step = { label, started: now };
      current.steps.push(step);
    }
    if (expected !== undefined) current.expected = expected;
  }

  function remaining(limit) {
    if (!current) return limit;
    const left = Math.floor(current.started + current.timeout - clock());
    if (left <= 0) {
      throw new Error(`页面「${current.title}」超过 ${current.timeout / 1000} 秒${current.expected ? `，等待 ${current.expected}` : ''}。`);
    }
    return Math.min(limit, left);
  }

  function command(label, elapsed) {
    if (current) current.commands[label] = (current.commands[label] ?? 0) + elapsed;
  }

  function observe(page) {
    if (current) current.observed = page;
  }

  function snapshot() {
    const now = clock();
    return pages.map(page => ({
      title: page.title, expected: page.expected, observed: page.observed,
      elapsedMs: (page.finished ?? now) - page.started, timeoutMs: page.timeout, commands: { ...page.commands },
      steps: page.steps.map(item => ({ label: item.label, elapsedMs: (item.finished ?? page.finished ?? now) - item.started })),
    }));
  }

  function clear() {
    pages = [];
    current = undefined;
    step = undefined;
  }

  return { begin, stage, remaining, command, observe, snapshot, clear };
}
