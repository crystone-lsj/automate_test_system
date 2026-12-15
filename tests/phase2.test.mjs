import test from 'node:test';
import assert from 'node:assert/strict';
import { mkdtemp, readFile, rm, writeFile } from 'node:fs/promises';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import { executeCase } from '../replay/replay-engine.mjs';
import { traceStore } from '../replay/trace-store.mjs';
import { deviceTools } from '../ios-mcp-device.mjs';
import { validate } from '../ios-mcp-server.mjs';
import { bundleId } from '../ios-device-session.mjs';
import { suites, explorationEntry } from '../学什么测试用例仓库/suites.mjs';

async function workspace(t) {
  const repo = await mkdtemp(join(tmpdir(), 'ios-phase2-'));
  t.after(() => rm(repo, { recursive: true, force: true }));
  return repo;
}
async function scenario(t, id) {
  const repo = await workspace(t);
  const testCase = id === 'hw-02-entry' ? explorationEntry : suites.find(s => s.id === 'after-class-homework').cases.find(c => c.id === id);
  const calls = [];
  const fixture = { course: 'fixture-secret', requiredExercise: '自我巩固', videoTimeoutSeconds: 180 };
  const state = { classId: 'private-id' };
  const page = {
    openLearning: () => state,
    openAllCourses: current => { assert.equal(current, state); return 'all'; },
    openCourse: (list, course) => { assert.equal(list, 'all'); calls.push(course); return state; },
    findHomework: (current, kind, course, exercise) => {
      assert.equal(current, state);
      assert.equal(course, fixture.course);
      return { picked: { name: exercise }, route: 'detail' };
    },
    openExploration: () => ({ route: 'native' }),
    startExplanation: () => {}, playVideo: ({ timeoutSeconds }) => { assert.equal(timeoutSeconds, fixture.videoTimeoutSeconds); },
    enterHomework: () => ({ state }), openRequiredCapture: (picked, current, exercise) => ({ state: current, exercise }),
    takePhoto: count => { assert.equal(count, 1); }, openRequiredConfirmation: () => {},
    confirmRequiredSubmission: () => { calls.push('submit'); }, checkRequiredResult: current => { assert.equal(current, state); },
    cancelCamera: () => {}, assertRequiredUnsubmitted: current => { assert.equal(current, state); }, reopenRequiredCamera: () => {},
  };
  const storage = traceStore(repo, 'ios', id);
  async function run(report = {}, mode) {
    await executeCase({ repo, platform: 'ios', fixture, testCase, report, mode,
      app: () => ({ afterClassHomework: page }), reset: () => { calls.push('reset'); }, offline: flag => calls.push(flag) });
    return report;
  }
  return { storage, calls, fixture, page, run, repo };
}
for (const id of ['hw-02-entry', 'hw-02', 'hw-04', 'hw-01']) {
  test(`${id}: record, independently verify, then run verified path with fresh inputs`, async t => {
    const { run, fixture, calls, storage } = await scenario(t, id);
    assert.equal((await run()).origin, 'script');
    const candidate = await storage.read('candidates');
    assert.doesNotMatch(JSON.stringify(candidate), /fixture-secret|private-id/);
    fixture.course = 'changed';
    fixture.videoTimeoutSeconds++;
    assert.equal((await run()).origin, 'candidates');
    assert.equal(await storage.read('candidates'), undefined);
    const verified = await storage.read('verified');
    assert.notEqual(verified.runId, verified.verifiedBy);
    assert.equal((await run()).origin, 'verified');
    assert.equal(calls.filter(c => c === true).length, 2);
    assert.deepEqual(calls.filter(c => c === 'fixture-secret' || c === 'changed'), ['fixture-secret', 'changed', 'changed']);
  });
}
test('never promote or retry a failed submission or subsequent assertion', async t => {
  const { run, page, calls, storage } = await scenario(t, 'hw-01');
  await run(); calls.length = 0;
  page.checkRequiredResult = () => { throw Object.assign(Error('unknown outcome'), { code: 'TRACE_MISS' }); };
  await assert.rejects(run(), /unknown outcome/);
  assert.equal(calls.filter(c => c === 'submit').length, 1);
  assert.ok(!calls.includes('reset'));
  assert.equal(await storage.read('verified'), undefined);
});
test('a changed route is quarantined, with just one clean restart', async t => {
  const { run, page, calls, storage } = await scenario(t, 'hw-02');
  await run(); await run();
  page.openExploration = () => ({ route: 'web' });
  const result = await run();
  assert.ok(result.fallback);
  assert.equal(calls.filter(c => c === 'reset').length, 1);
  assert.ok(await storage.read('disabled'));
  assert.equal(await storage.read('verified'), undefined);
  assert.equal((await storage.read('candidates')).steps[4].route, 'web');
});
test('incomplete video saves only passed steps, no false pass or premature verification', async t => {
  const { run, page, storage } = await scenario(t, 'hw-02');
  page.playVideo = () => { throw Error('video did not finish'); };
  await assert.rejects(run(), /video did not finish/);
  assert.equal((await storage.read('fragments')).steps.length, 6);
  assert.equal(await storage.read('candidates'), undefined);
  page.playVideo = () => {};
  assert.equal((await run()).origin, 'fragments');
  assert.equal(await storage.read('verified'), undefined);
});
test('corrupt, reordered or wrong-platform data cannot change the action list', async t => {
  const { run, storage, repo } = await scenario(t, 'hw-02');
  await run();
  const candidate = await storage.read('candidates');
  for (const value of ['{', JSON.stringify({ ...candidate, platform: 'android' }), JSON.stringify({ ...candidate, steps: candidate.steps.reverse() })]) {
    await writeFile(join(repo, storage.path('candidates')), value);
    const report = await run();
    assert.equal(report.origin, 'script');
    assert.equal(report.warnings.length, 1);
    assert.equal(report.events[0].action, 'open-learning');
  }
  assert.throws(() => traceStore(repo, 'ios', '../outside'));
});

test('MCP uses fresh native identities, blocks ambiguity, and only promotes after observing the target', async t => {
  const repo = await workspace(t);
  let position = 10, copies = 1, tapped;
  const button = label => `<XCUIElementTypeButton label="${label}" x="${position}" y="10" width="30" height="40" visible="true" enabled="true"/>`;
  const wdaFetch = async (url, opts) => {
    let value;
    if (url.endsWith('/activeAppInfo')) value = { bundleId };
    if (url.endsWith('/source')) value = tapped ? button('题目列表') : button('学习').repeat(copies);
    if (url.endsWith('/tap')) tapped = JSON.parse(opts.body);
    return { ok: true, json: async () => ({ value, sessionId: 'temp' }) };
  };
  const { invoke } = deviceTools({ caseRepo: repo, folder: repo, wdaFetch });
  const first = (await invoke('get_native_elements')).elements[0];
  await invoke('click_element', { id: first.id });
  const { segment: id } = await invoke('verify_step', { text: '题目列表' });
  validate('replay_segment', { id });
  const store = traceStore(repo, 'ios', id);
  const data = await readFile(join(repo, store.path('candidates')), 'utf8');
  assert.ok(!data.includes(first.id));
  assert.doesNotMatch(data, /学习|题目列表/);
  tapped = undefined; copies = 2; position = 230;
  await assert.rejects(invoke('replay_segment', { id }), /不唯一/);
  assert.equal(tapped, undefined);
  assert.equal(await store.read('verified'), undefined);
  copies = 1;
  assert.equal((await invoke('replay_segment', { id })).verified, true);
  assert.deepEqual(tapped, { x: 245, y: 30 });
  assert.ok(await store.read('verified'));
});

test('homework selects first student in screen order even when Appium returns cards out of order', async () => {
  const { createApp } = await import('../学什么测试用例仓库/app.mjs');
  const picker = '<XCUIElementTypeStaticText name="选择学员" visible="true"/>';
  const home = '<XCUIElementTypeButton name="我的" visible="true"/><XCUIElementTypeStaticText name="我的订单" visible="true"/>';
  const rects = { second: { x: 180, y: 80, width: 150 }, first: { x: 10, y: 80, width: 150 }, grade: { x: 10, y: 40, width: 75 } };
  let clicked;
  const app = createApp({ firstStudent: true, setStage() {}, async request(method, route, body) {
    if (route === '/alert/text') return '';
    if (route === '/source') return clicked ? home : picker;
    if (route === '/elements') return body.using === 'xpath' ? Object.keys(rects).map(id => ({ 'element-6066-11e4-a52e-4f735466cecf': id })) : [];
    if (route.endsWith('/rect')) return rects[route.split('/')[2]];
    if (route.endsWith('/click')) { clicked = route.split('/')[2]; return; }
    assert.fail(route);
  } });
  await app.prepareForBusinessTests({ initialTree: picker });
  assert.equal(clicked, 'first');
});

test('system permission monitor and fallback select explicit allow actions only', async () => {
  const { configurePermissions, permissionLabels, autoClickAlertSelector } = await import('../adapters/ios-permissions.mjs');
  const { handleSystemPermission } = await import('../学什么测试用例仓库/pages/system-permissions.mjs');
  let settings;
  assert.ok(await configurePermissions('temp', async (method, route, data) => {
    assert.equal(route, '/session/temp/appium/settings');
    if (method === 'POST') settings = data.settings;
    return settings;
  }));
  assert.equal(settings.autoClickAlertSelector, autoClickAlertSelector);
  for (const label of ['不允许', '确定', '取消', '允许一次', '确定提交', '去提交', '同意并进入', '已拍全，直接提交', 'Pay', 'OK']) {
    assert.ok(!permissionLabels.includes(label));
  }
  for (const [text, labels, expected] of [
    ['允许“学什么”使用无线数据？', ['仅限无线局域网', '不允许', '无线局域网与蜂窝网络'], '无线局域网与蜂窝网络'],
    ['允许“学什么”查找并连接到本地网络中的设备？', ['不允许', '允许'], '允许'],
    ['“学什么”想访问您的照片', ['选择照片', '允许完全访问'], '允许完全访问'],
    ['“学什么” Would Like to Access the Camera', ['Don’t Allow', 'Allow'], 'Allow'],
    ['允许“学什么”使用位置？', ['允许一次', '使用App时允许'], '使用App时允许'],
    ['学什么 确认提交照片吗？', ['允许', '确定提交'], undefined],
    ['学什么 已拍照片将会丢失', ['取消', '确定'], undefined],
    ['学什么 允许付款？', ['允许', '不允许'], undefined],
    ['相机权限', ['允许'], undefined],
  ]) {
    let selected;
    const result = await handleSystemPermission({ request: async () => text, setStage() {}, mobile: async (_, args) => {
      if (args.action === 'getButtons') return labels;
      selected = args.buttonLabel;
    } });
    assert.equal(selected, expected);
    assert.equal(result.handled, Boolean(expected));
  }
});

test('failed photo submission can only preserve the safe navigation prefix', async t => {
  const { run, page, storage } = await scenario(t, 'hw-01');
  page.confirmRequiredSubmission = () => { throw Error('device timed out'); };
  await assert.rejects(run(), /device timed out/);
  const prefix = await storage.read('fragments');
  assert.equal(prefix.steps.at(-1).action, 'open-camera');
  assert.ok(!prefix.steps.some(step => ['take-photo', 'submit-once'].includes(step.action)));
  assert.equal(await storage.read('candidates'), undefined);
});

test('explicit re-record keeps the previous verified copy until the new recording succeeds', async t => {
  const { run, page, storage } = await scenario(t, 'hw-02');
  await run(); await run();
  const previous = await storage.read('verified');
  page.playVideo = () => { throw Error('interrupted'); };
  await assert.rejects(run({}, 'record'), /interrupted/);
  assert.deepEqual(await storage.read('verified'), previous);
  page.playVideo = () => {};
  await run({}, 'record');
  assert.deepEqual(await storage.read('disabled'), previous);
  assert.equal((await run()).origin, 'candidates');
});
