const defaultPageTimeoutMs = 45_000;

export function createPageTiming(clock = () => performance.now()) {
  let paused=0, frozen;
  const excluded=()=>paused+(frozen===undefined?0:clock()-frozen);
  const now=()=>Date.now()-Math.round(excluded());
  async function pause(run) {
    if (frozen!==undefined) throw Error('页面计时已暂停');
    frozen=clock();
    try {return await run();}
    finally {
      const elapsed=clock()-frozen;
      paused+=elapsed;
      if (current) current.paused+=elapsed;
      if (step) step.paused+=elapsed;
      frozen=undefined;
    }
  }
  let pages = [];
  let current;
  let step;

  function begin(title, { timeout = defaultPageTimeoutMs, expected = '' } = {}) {
    const now = clock();
    if (current) current.finished = now;
    current = { title, expected, started: now, timeout, paused:0, commands: {}, steps: [] };
    pages.push(current);
    step = undefined;
  }

  function stage(label, expected) {
    if (!current) return;
    if (step?.label !== label) {
      const now = clock();
      if (step) step.finished = now;
      step = { label, started: now, paused:0 };
      current.steps.push(step);
    }
    if (expected !== undefined) current.expected = expected;
  }

  function remaining(limit) {
    if (!current) return limit;
    const left = Math.floor(current.started + current.timeout + current.paused - (frozen??clock()));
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
      elapsedMs: (page.finished ?? now) - page.started - page.paused, pausedMs:page.paused, timeoutMs: page.timeout, commands: { ...page.commands },
      steps: page.steps.map(item => ({ label: item.label, elapsedMs: (item.finished ?? page.finished ?? now) - item.started - item.paused })),
    }));
  }

  function clear() {
    pages = [];
    current = undefined;
    step = undefined;
  }

  return { now, pause, begin, stage, remaining, command, observe, snapshot, clear };
}
