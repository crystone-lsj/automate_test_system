import test from 'node:test';
import assert from 'node:assert/strict';
import { mkdtemp, rm } from 'node:fs/promises';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import { nativeElements } from '../ios-mcp-device.mjs';
import { deviceTools } from '../ios-mcp-device.mjs';
import { tapwrightDefinitions } from '../agent/tapwright-device.mjs';
import { executionMode } from '../agent/suite-agent.mjs';

test('Tapwright mode exposes secure native fields and ordinary business actions', () => {
  const xml = '<XCUIElementTypeApplication visible="true" x="0" y="0" width="390" height="844">'
    + '<XCUIElementTypeSecureTextField visible="true" enabled="true" name="password" placeholderValue="密码" x="20" y="200" width="350" height="44"/>'
    + '<XCUIElementTypeButton visible="true" enabled="true" label="提交" x="20" y="300" width="350" height="44"/>'
    + '</XCUIElementTypeApplication>';
  const fields = nativeElements(xml, true, true, true);
  assert.equal(fields.length, 2);
  assert.equal(fields[0].role, 'SecureTextField');
  assert.equal(fields[0].search, true);
  assert.equal(fields[1].clickable, true);
});

test('Tapwright MCP surface uses a single look/action vocabulary', () => {
  const names = new Set(tapwrightDefinitions.map(tool => tool.name));
  for (const name of ['look', 'tap', 'type_text', 'scroll', 'back', 'switch_context', 'verify']) {
    assert.ok(names.has(name), name);
  }
});

test('agent-owned execution mode is selectable when a Codex gateway is available', () => {
  assert.equal(executionMode({ mode: 'agent-owned', provider: 'sdk', key: 'test-key' }), 'agent');
});

test('agent-owned native input sends WDA keys to a secure field', async () => {
  const folder = await mkdtemp(join(tmpdir(), 'tapwright-agent-test-'));
  const xml = '<XCUIElementTypeApplication visible="true" x="0" y="0" width="390" height="844">'
    + '<XCUIElementTypeSecureTextField visible="true" enabled="true" name="password" placeholderValue="密码" x="20" y="200" width="350" height="44"/>'
    + '</XCUIElementTypeApplication>';
  const wdaCalls = [];
  const wdaFetch = async (url, options = {}) => {
    const path = new URL(url).pathname;
    const body = options.body ? JSON.parse(options.body) : undefined;
    wdaCalls.push({ path, body });
    if (path === '/status') return { ok: true, status: 200, async json() { return { sessionId: 'wda' }; } };
    const value = path.endsWith('/wda/activeAppInfo') ? { bundleId: 'com.student.learnwhat' }
      : path.endsWith('/source') ? xml : null;
    return { ok: true, status: 200, async json() { return { value }; } };
  };
  try {
    const api = deviceTools({ session: 'appium', folder, agentOnly: true, agentOwned: true, wdaFetch,
      call: async () => { throw Error('unexpected Appium call'); } });
    const view = await api.invoke('get_native_elements');
    const field = view.elements.find(element => element.search);
    assert.ok(field);
    await api.invoke('input_text', { id: field.id, text: 'gs515189' });
    const keys = wdaCalls.find(call => call.path.endsWith('/wda/keys'));
    assert.deepEqual(keys.body.value, [...'gs515189']);
  } finally {
    await rm(folder, { recursive: true, force: true });
  }
});
