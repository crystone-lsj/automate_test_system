import assert from 'node:assert/strict';
import { spawn } from 'node:child_process';
import { once } from 'node:events';
import { mkdtemp, readFile, rm } from 'node:fs/promises';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import { createInterface } from 'node:readline';
import { test } from 'node:test';
import { createPilot, startupController } from '../ios-codex-pilot.mjs';

const required = ['open-learning', 'enter-exercise', 'open-camera', 'take-one-photo', 'open-confirmation',
  'submit-once', 'check-return', 'check-submitted', 'check-grading'];

function device(steps, failingStep) {
  let cursor = 0;
  let submissions = 0;
  return {
    done: () => cursor === steps.length,
    submissions: () => submissions,
    observe: async () => ({ page: '巩固练习', status: 'mock device', done: cursor === steps.length, actions: steps.slice(cursor, cursor + 1).map(id => ({
      id, label: id, async run() {
        if (id === 'submit-once') submissions++;
        if (id === failingStep) throw new Error('已返回原讲次，尚未确认本次提交生效');
        cursor++;
      },
    })) }),
  };
}

test('MCP records a successful test, replays with different waits and blocks duplicate submission', async t => {
  const work = await mkdtemp(join(tmpdir(), 'ios-codex-test-'));
  t.after(() => rm(work, { recursive: true, force: true }));
  let duplicateRejected = 0;
  let threads = 0;
  class TestCodex {
    constructor({ config }) { this.mcp = config.mcp_servers.ios_test; }
    startThread() {
      threads++;
      return { run: async () => {
        const child = spawn(this.mcp.command, this.mcp.args, { stdio: ['pipe', 'pipe', 'inherit'] });
        const closed = once(child, 'close');
        const lines = createInterface({ input: child.stdout })[Symbol.asyncIterator]();
        let id = 0;
        async function rpc(method, params) {
          child.stdin.write(`${JSON.stringify({ jsonrpc: '2.0', id: ++id, method, params })}\n`);
          const response = JSON.parse((await lines.next()).value);
          assert.equal(response.id, id);
          assert.ok(!response.error, JSON.stringify(response));
          return response.result;
        }
        async function tool(name, args = {}) {
          return JSON.parse((await rpc('tools/call', { name, arguments: args })).content[0].text);
        }
        try {
          assert.equal((await rpc('initialize', { protocolVersion: '2025-11-25' })).protocolVersion, '2025-11-25');
          assert.equal((await rpc('tools/list')).tools.length, 2);
          while (true) {
            const state = await tool('observe');
            if (state.done || state.error) break;
            const input = { revision: state.revision, action: state.actions[0].id };
            if ((await tool('act', input)).error) break;
            if (input.action === 'submit-once') {
              assert.match((await tool('act', input)).error, /失效/);
              duplicateRejected++;
            }
          }
        } finally {
          child.stdin.end();
          assert.equal((await closed)[0], 0);
        }
      } };
    }
  }
  const open = (mode, attempt) => createPilot({ mode, caseRepo: work, work, reportDir: work, attempt, redact: String, Codex: TestCodex });
  const read = file => readFile(join(work, file), 'utf8').then(JSON.parse);
  const candidates = 'regressions/candidates/hw-01.json';
  const guided = await open('guided', 1);
  t.after(() => guided.finish(false));
  await guided.run('startup', startupController(async () => {}), 'startup');
  const first = device([required[0], 'wait-learning', 'scroll-down', ...required.slice(1)]);
  await guided.run('business', first, 'HW-01');
  assert.equal(first.submissions(), 1);
  assert.equal(duplicateRejected, 1);
  assert.equal(threads, 1);
  assert.equal((await guided.finish(true)).script, candidates);
  const candidate = await read(candidates);
  assert.ok(candidate.steps.includes('wait-learning'));

  const replay = await open('replay', 2);
  await replay.run('startup', startupController(async () => {}), 'startup');
  const second = device([required[0], 'enter-course', 'expand-lesson', ...required.slice(1)]);
  await replay.run('business', second, 'HW-01');
  assert.equal(second.submissions(), 1);
  assert.equal((await replay.finish(true)).script, 'regressions/verified/hw-01.json');

  const rejected = await open('guided', 3);
  t.after(() => rejected.finish(false));
  await rejected.run('startup', startupController(async () => {}), 'startup');
  const third = device(required, 'check-submitted');
  await assert.rejects(rejected.run('business', third, 'HW-01'), /尚未确认本次提交生效/);
  assert.equal(third.submissions(), 1);
  assert.equal((await rejected.finish(false)).script, undefined);
  assert.equal((await read('hw-01-codex-3.json')).passed, false);
  assert.deepEqual(await read(candidates), candidate);
});
