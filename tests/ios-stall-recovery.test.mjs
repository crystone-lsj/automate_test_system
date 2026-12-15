import { test } from 'node:test';
import assert from 'node:assert/strict';
import { mkdtemp, readFile, rm, access } from 'node:fs/promises';
import { join } from 'node:path';
import { tmpdir } from 'node:os';
import { chooseRecovery, createRecovery, deviceProbe } from '../ios-stall-recovery.mjs';

const tree = '<XCUIElementTypeStaticText visible="true" name="完善学校信息"/><XCUIElementTypeButton visible="true" name="稍后再说"/>';
async function setup(t) {
  const caseRepo = await mkdtemp(join(tmpdir(), 'ios-stall-'));
  t.after(() => rm(caseRepo, { recursive: true, force: true }));
  const calls = [];
  let now = 0;
  const probe = deviceProbe({ context: () => 'NATIVE_APP', async request(method, path) {
    calls.push(path);
    if (path === '/source') return tree;
    if (path === '/elements') return [{ 'element-6066-11e4-a52e-4f735466cecf': 'guide' }];
    if (path !== '/element/guide/click') throw new Error(path);
  } });
  const decisions = [];
  const open = (options = {}) => createRecovery({ caseRepo, id: 'hw-01', key: 'mock-api-secret',
    remaining: limit => limit, clock: () => now, probe,
    decide: async ({summary}) => { decisions.push(summary); return { action: 'dismiss-later', tokens: 14 }; }, ...options });
  const tick = async (guard, delta, progress = 'stable') => {
    now += delta;
    return guard.stalled({ tree, progress });
  };
  async function stall(guard) {
    await tick(guard, 0);
    await tick(guard, 5100);
    return tick(guard, 700);
  }
  return { open, calls, decisions, tick, stall, script: join(caseRepo, 'regressions/recovery/hw-01.json') };
}

test('fast paths, changing pages and missing keys use no model or additional device calls', async t => {
  const {open, calls, decisions, tick, stall} = await setup(t);
  const run = await open();
  const guard = run.checkpoint('lesson');
  for (let i = 0; i < 10; i++) await tick(guard, 3000, i);
  guard.passed();
  assert.equal((await run.finish(true)).calls, 0);
  const offline = await open({ key: '' });
  await stall(offline.checkpoint('lesson'));
  assert.deepEqual(decisions, []);
  assert.deepEqual(calls, []);
});

test('a verified guide dismissal becomes an executable per-case step, reusable offline', async t => {
  const {open, calls, decisions, script, stall} = await setup(t);
  const run = await open();
  const guard = run.checkpoint('订单 / 课程列表');
  assert.equal(await stall(guard), true);
  guard.passed();
  await assert.rejects(access(script), { code: 'ENOENT' });
  const result = await run.finish(true);
  assert.equal(result.tokens, 14);
  assert.equal(result.calls, 1);
  const content = await readFile(script, 'utf8');
  assert.doesNotMatch(content, /mock-api-secret|完善学校|订单|guide\/click/);
  assert.equal(JSON.parse(content).rules[0].action, 'dismiss-later');
  const rerun = await open({ key: '' });
  const same = rerun.checkpoint('订单 / 课程列表');
  assert.equal(await stall(same), true);
  same.passed();
  assert.equal((await rerun.finish(true)).calls, 0);
  assert.equal(decisions.length, 1);
  assert.equal(calls.filter(path => path.endsWith('/click')).length, 2);
});

test('unexpected actions, failed assertions and unresolved waits never update the regression', async t => {
  const {open, stall, calls, script} = await setup(t);
  for (const [succeeded, resolved] of [[false,true],[true,false]]) {
    const run = await open();
    const guard = run.checkpoint('lesson');
    await stall(guard);
    if (resolved) guard.passed();
    await run.finish(succeeded);
    await assert.rejects(access(script), {code:'ENOENT'});
  }
  const before = calls.length;
  const unsafe = await open({ decide: async () => ({ action: 'submit-once' }) });
  await stall(unsafe.checkpoint('lesson'));
  assert.equal(calls.length, before);
  const stale = await open({ probe: deviceProbe({ context: () => 'NATIVE_APP', request: async (_, path) => {
    assert.equal(path, '/source'); return '<XCUIElementTypeAlert visible="true" name="隐私政策"/>';
  } }) });
  await stall(stale.checkpoint('lesson'));
  assert.equal((await stale.finish(true)).script, undefined);
});

test('at most two requests per case, no retry after API failure, no raw errors in report', async t => {
  const {open, stall} = await setup(t);
  const run = await open();
  for (const step of ['one','two','three']) await stall(run.checkpoint(step));
  assert.equal((await run.finish(false)).calls, 2);
  const unavailable = await open({ decide: async () => { throw new Error('private data'); } });
  await stall(unavailable.checkpoint('first'));
  await stall(unavailable.checkpoint('second'));
  const outcome = await unavailable.finish(false);
  assert.equal(outcome.calls, 1);
  assert.doesNotMatch(JSON.stringify(outcome), /private data/);
});

test('API payload is restricted to control state and validated against the offered choices', async () => {
  const summary = {surface:'web',goal:'find-list-item',kind:'content',loading:false,actions:['scroll-list']};
  const invoke = action => chooseRecovery({ key:'secret', model:'test', summary, timeout:5000, fetchImpl: async (url, options) => {
    assert.equal(url, 'https://api.openai.com/v1/responses');
    assert.equal(options.headers.Authorization, 'Bearer secret');
    assert.equal(JSON.parse(options.body).store, false);
    assert.deepEqual(JSON.parse(JSON.parse(options.body).input), summary);
    assert.doesNotMatch(options.body, /secret/);
    return { ok:true, json: async () => ({ status:'completed', output:[{type:'message',content:[{type:'output_text',text:JSON.stringify({action})}]}], usage:{total_tokens:42} }) };
  } });
  assert.deepEqual(await invoke('scroll-list'), { action:'scroll-list',tokens:42 });
  await assert.rejects(invoke('submit-once'), /invalid action/);
});

test('WebView probe checks the list position again before scrolling and ignores checkout dialogs', async () => {
  const { runInNewContext } = await import('node:vm');
  const element = { getBoundingClientRect: () => ({ left: 0, right: 200, top: 0, bottom: 200, height: 200, width: 200 }) };
  const list = { ...element, scrollTop: 0, scrollHeight: 800, clientHeight: 200 };
  let dialog;
  const document = { scrollingElement: list, querySelectorAll(selector) {
    if (selector.includes('role="dialog"')) return dialog ? [dialog] : [];
    if (selector.includes('.learning-tasks')) return [list];
    return [];
  } };
  const probe = deviceProbe({ context: () => 'WEBVIEW_4', async request(_, path, {script, args}) {
    assert.equal(path, '/execute/sync');
    return runInNewContext(`(function(){${script}})(...args)`, { args, document, location: { pathname:'/learning',hash:'' },
      getComputedStyle: () => ({ overflowY:'auto' }), innerHeight: 800, innerWidth: 600 });
  } });
  const first = await probe({scroll:true});
  assert.equal(first.actions[0], 'scroll-list');
  list.scrollTop = 40;
  assert.equal(await first.execute('scroll-list'), false);
  assert.equal(list.scrollTop, 40);
  const latest = await probe({scroll:true});
  assert.equal(await latest.execute('scroll-list'), true);
  assert.equal(list.scrollTop, 190);
  dialog = {...element, innerText: '新功能介绍 确认支付'};
  assert.equal((await probe({scroll:true})).actions.length, 0);
});

test('normal loading, login and payment sheets do not ask the model to take over', async t => {
  const {open, tick, decisions} = await setup(t);
  const run = await open();
  for (const [i, markup] of ['<XCUIElementTypeActivityIndicator visible="true"/>',
    '<XCUIElementTypeAlert visible="true" name="确认支付"/>', '<XCUIElementTypeSecureTextField visible="true"/>'].entries()) {
    const wait = run.checkpoint(`page ${i}`);
    await tick(wait, 0);
    for (let attempt = 0; attempt < 3; attempt++) {
      await tick(run.checkpoint('advance clock'), 5100);
      await wait.stalled({tree: markup, progress:'stable'});
    }
  }
  assert.equal(decisions.length, 0);
});

test('custom gateway and key stay paired even when a different environment endpoint is configured', async t => {
  const { readRecoveryConfig } = await import('../ios-stall-recovery.mjs');
  const { writeFile } = await import('node:fs/promises');
  const tools = await mkdtemp(join(tmpdir(), 'ios-config-'));
  t.after(() => rm(tools, { recursive:true, force:true }));
  const file = join(tools, 'recovery.local.json');
  const env = { OPENAI_API_KEY:'other', OPENAI_BASE_URL:'https://other.example/v1' };
  await writeFile(file, JSON.stringify({baseUrl:'https://gateway.example/v1/responses/', model:'demo', key:'private'}));
  const config = await readRecoveryConfig(tools, env);
  assert.deepEqual(config, {baseUrl:'https://gateway.example/v1',model:'demo',key:'private'});
  await chooseRecovery({...config, summary:{actions:['scroll-list']}, timeout:1000, fetchImpl:async (url,options) => {
    assert.equal(url, 'https://gateway.example/v1/responses');
    assert.equal(options.redirect, 'error');
    assert.equal(options.headers.Authorization,'Bearer private');
    return {ok:true,json:async () => ({ status:'completed',output:[{type:'message',content:[{type:'output_text',text:'{"action":"stop"}'}]}] })};
  }});
  await writeFile(file, JSON.stringify({baseUrl:'http://gateway.example/v1',key:'private',model:'demo'}));
  assert.equal((await readRecoveryConfig(tools, env)).key, '');
});

test('only HW-02 can recover via a confirmed same-lesson, first-question play control', async t => {
  const { locateLessonVideo } = await import('../学什么测试用例仓库/pages/after-class-homework.mjs');
  const xml = (label, y, type='StaticText') => `<XCUIElementType${type} name="${label}" visible="true" enabled="true" x="24" y="${y}" width="387" height="81"/>`;
  const page = xml('第5讲 专属探索', 120) + xml('第 1 题',355) + xml('播放视频讲解',413,'Button')
    + xml('拍照上传&#10;+8',413,'Button') + xml('第 2 题',530) + xml('播放视频讲解',588,'Button');
  assert.equal(locateLessonVideo(page,'第5讲').y,413);
  for (const invalid of [page.replace('第5讲', '第6讲'), page.replace('播放视频讲解','拍照上传'),
    page + xml('播放视频讲解',423,'Button'), page + xml('提交作业',423,'Alert')]) {
    assert.equal(locateLessonVideo(invalid,'第5讲'),undefined);
  }
  const { open, stall } = await setup(t);
  let clicks = 0;
  const options = {goal:'play-lesson-video',videoProbe:async () => ({kind:'lesson-video',surface:'native',signature:'question-1',
    actions:['open-lesson-video'], execute:async () => {clicks++;return true;}})};
  const run = await open({id:'hw-02',probe:async () => {throw new Error('Appium queue blocked');},decide:async ({summary}) => {
    assert.deepEqual(summary.actions,['open-lesson-video']);return {action:'open-lesson-video'};
  }});
  const guard = run.checkpoint('video',options);
  assert.equal(await stall(guard),true);
  guard.passed();
  assert.equal((await run.finish(true)).script,'regressions/recovery/hw-02.json');
  const again = await open({id:'hw-02',key:''});
  assert.equal(await stall(again.checkpoint('video',options)),true);
  assert.equal((await again.finish(true)).calls,0);
  const other = await open({id:'hw-03',probe:options.videoProbe});
  await stall(other.checkpoint('video',options));
  assert.equal((await other.finish(false)).calls,0);
  assert.equal(clicks,2);
});
