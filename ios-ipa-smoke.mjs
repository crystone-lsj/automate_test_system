import {directHandoff,needsHandoff} from './agent/direct-handoff.mjs';
import {continuousSession} from './agent/continuous-session.mjs';
import {caseScript} from './agent/case-script.mjs';
import {snapshots} from './evidence/snapshots.mjs';
import {scanList} from './evidence/list-scanner.mjs';
import {verificationSession} from './verification/assertion-engine.mjs';
import {withFrame} from './agent/visual-frame.mjs';
import {pageStability,guardedQuery,stableRead,nativeReadiness} from './agent/page-stability.mjs';
import {informational} from './agent/operation-feedback.mjs';
import {assertionDevice,reviewAssertion} from './agent/assertion-review.mjs';
import {runMonitor} from './agent/run-monitor.mjs';
import {reviewLogin} from './agent/startup-review.mjs';
import { taskMemory } from './agent/task-memory.mjs';
import { createBusiness } from './analysis/workspace.mjs';
import { clean as cleanEvidence } from './analysis/readers.mjs';
import { imageFilter } from './agent/visual-image.mjs';
import { executionMode, suiteAgent, runTools, interruptibleApp } from './agent/suite-agent.mjs';
import { planningDevice } from './agent/planning-device.mjs';
import { suiteGoals } from './agent/exploration.mjs';
import { executionContext } from './agent/execution-context.mjs';
import { aiScheduler } from './agent/ai-scheduler.mjs';
import { terminalProgress } from './ios-terminal-progress.mjs';
import { readLearned, derivedCases, validateContinuation } from './agent/case-learning.mjs';
import { faultRuntime } from './agent/fault-runtime.mjs';
import { runnerRecovery } from './agent/runner-recovery.mjs';
import { runAutonomousCase } from './agent/autonomous-case.mjs';
import { digest, exclusiveDevice } from './agent/device.mjs';
import { resolveTarget } from './locator/hybrid.mjs';
import { localVision } from './locator/vision.mjs';
import { executeCase } from './replay/replay-engine.mjs';
import { lendDevice } from './ios-mcp-bridge.mjs';
import { deviceTools } from './ios-mcp-device.mjs';
import { createDriver, request, bundleId, wdaPort, wiredDevices } from './ios-device-session.mjs';
import { readRecoveryConfig } from './ios-stall-recovery.mjs';
import { execFile } from 'node:child_process';
import { access, mkdir, mkdtemp, readFile, rm, stat, writeFile } from 'node:fs/promises';
import { tmpdir } from 'node:os';
import { dirname, join, resolve } from 'node:path';
import { createInterface } from 'node:readline';
import { setTimeout as delay } from 'node:timers/promises';
import { fileURLToPath, pathToFileURL } from 'node:url';
import { promisify } from 'node:util';
import { createPageTiming } from './ios-page-timing.mjs';
import { createPilot, startupController } from './ios-codex-pilot.mjs';

const exec = promisify(execFile);
const listMode = ['--list-suites', '--list-regressions'].includes(process.argv[2]) ? process.argv[2] : null;
const interactive = process.argv[3] === '--interactive';
const caseRepo = resolve(process.env.IOS_TEST_CASE_REPO || fileURLToPath(new URL('./学什么测试用例仓库/', import.meta.url)));

const learnedEntries=process.env.IOS_CODEX_MODE==='script'?[]:await readLearned(caseRepo);
async function loadSelections() {
  const registry = join(caseRepo, 'suites.mjs');
  const { suites, startupCase, explorationEntry } = await import(pathToFileURL(registry));
  if (!Array.isArray(suites) || suites.length === 0) throw new Error('suites.mjs 中没有测试套件。');

  const cases = new Map();
  const suiteIds = new Set();
  const singleCaseIds = new Set();
  const validEntry = entry => entry && typeof entry.id === 'string' && /^[a-zA-Z0-9_-]+$/.test(entry.id)
    && typeof entry.title === 'string' && entry.title.trim() && !/[\x00-\x1f\x7f]/.test(entry.title);
  if (startupCase !== undefined && (!validEntry(startupCase) || typeof startupCase.run !== 'function')) {
    throw new Error('startupCase 需要有效的 ID、名称和 run(app) 方法。');
  }
  for (const suite of suites) {
    if (!validEntry(suite) || suiteIds.has(suite.id) || !Array.isArray(suite.cases) || !suite.cases.length) {
      throw new Error('套件需要唯一的 ID、名称和至少一条用例。');
    }
    suiteIds.add(suite.id);
    const seen = new Set();
    for (const testCase of suite.cases) {
      if (!validEntry(testCase) || typeof testCase.run !== 'function' || seen.has(testCase.id)
          || (cases.has(testCase.id) && cases.get(testCase.id) !== testCase)) {
        throw new Error(`套件 ${suite.id} 包含无效或重复的用例。`);
      }
      seen.add(testCase.id);
      cases.set(testCase.id, testCase);
      if (suite.showSingleCases !== false) singleCaseIds.add(testCase.id);
    }
  }
  const singleCases = [...singleCaseIds].map(id => {
    const testCase = cases.get(id);
    return { id: `case:${id}`, parent:suites.find(item=>item.cases.includes(testCase)), title: `单条用例 · ${testCase.title}`, cases: [testCase] };
  });
  if (explorationEntry) singleCases.push({ id: 'case:hw-02-entry', title: explorationEntry.title, cases: [explorationEntry] });
  for(const parent of suites)for(const testCase of derivedCases(parent,learnedEntries)) {
    singleCases.push({id:`case:${testCase.id}`,parent,title:testCase.title,cases:[testCase]});
  }
  return [...suites, ...singleCases].map(suite => {
    const active=suite.parent?[]:derivedCases(suite,learnedEntries).filter(c=>c.continuation && c.learned.status==='ACTIVE');
    return {...suite,cases:[...suite.cases,...active],startupCase};
  });
}

let selections;
try {
  selections = await loadSelections();
} catch (error) {
  console.error(`无法读取用例仓库 ${caseRepo}。${error.message}`);
  process.exit(2);
}
if (listMode) {
  const entries = listMode === '--list-regressions' ? selections.filter(entry =>
    !entry.id.startsWith('case:') && entry.cases.some(testCase => testCase !== entry.startupCase)) : selections;
  for (const { id, title } of entries) console.log(`${id}\t${title}`);
  process.exit(0);
}
const suiteId = process.env.IOS_TEST_SUITE || 'smoke';
const suite = selections.find(candidate => candidate.id === suiteId);
if (!suite) {
  console.error(`找不到测试选项 ${suiteId}`);
  process.exit(2);
}
const baseSuite=suite.parent??suite;
const results = [];
const attempts = new Map();
const { IOS_TEST_PHONE: legacyPhone, IOS_TEST_PASSWORD: legacyPassword } = process.env;
let phone;
let password;
const accountsFile = new URL('./.ios-test-accounts.local.json', import.meta.url);
const ipa = resolve(process.argv[2] ?? 'input/learnwhat.ipa');
const tools = fileURLToPath(new URL('.ios-smoke-tools/', import.meta.url));
const report = resolve(process.env.IOS_SMOKE_REPORT_PATH ?? 'reports/ios-smoke.xml');
const driver = createDriver(tools);
const work = await mkdtemp(join(tmpdir(), 'gslearnwhat-smoke-'));
const started = Date.now();
let session;
let deviceId;
let failure;
let stage = 'Read IPA metadata';
const timing = createPageTiming();
const stability=pageStability({onToast:async()=>{
  noteLocal('预期交互：等待临时提示自动消失，继续核对原步骤');
  await captureEvent('临时提示');
},onModal:key=>captureEvent('页面弹窗',key),onNativeDialog:()=>captureEvent('原生弹窗'),report:entry=>{
  timing.stability(entry);
  if(entry.status==='timeout' || entry.ms>=1200)console.log(`[页面稳定] ${entry.surface} · ${entry.status} · ${entry.attempts} 次观察 · ${entry.ms} ms`);
}});
let evidenceId = 0;
let currentContext;
let driverTimedOut = false;
let startupPassed = false;
let paymentHandoffUnresolved = false;
let preparedDevice;
let installedOnce = false;
let buildInfo;
let wdaSession;
async function directWda(route, body, timeout = 4500) {
  if (!session) throw new Error('未连接测试设备');
  const response = await fetch(`http://127.0.0.1:${wdaPort}${route}`, {
    method: body ? 'POST' : 'GET', redirect: 'error', signal: AbortSignal.timeout(timeout),
    headers: body ? { 'Content-Type': 'application/json' } : undefined,
    body: body ? JSON.stringify(body) : undefined,
  });
  const result = await response.json();
  if (!response.ok || result.value?.error) throw new Error(`WDA ${response.status} ${result.value?.error || '请求失败'}`);
  return result;
}
async function nativeRequest(route, body) {
  lease.assertOwner();
  if (!wdaSession) {
    wdaSession = (await directWda('/status', null, 1800)).sessionId;
    if (!wdaSession) throw new Error('无法读取本轮 WDA 会话');
  }
  const read=async()=> (await directWda(`/session/${encodeURIComponent(wdaSession)}${route}`, body, timing.remaining(5500))).value;
  if(route==='/source' && !body && shouldSettle())return stability.native(read,timing.remaining(15000));
  return read();
}

const lease=exclusiveDevice();
const borrowedDevice={session:()=>session,context:()=>currentContext,uncertain:()=>driverTimedOut,
  foreground:async()=> (await directWda('/wda/activeAppInfo')).value?.bundleId===bundleId,
  folder:dirname(report),timeout:()=>{driverTimedOut=true;},info:()=>({type:buildInfo?.device,os:buildInfo?.os})};
let recovery;
let replayOffline = false;
let localEvents = [];
let preservedEvidence;
function noteLocal(event) {
  if (localEvents.length >= 40 || localEvents.at(-1) === event) return;
  localEvents.push(event);
  console.log(`[本地定位] ${event}`);
}
const recognize = localVision({ tools, work, remaining: timing.remaining, note: noteLocal,
  screenshot: async () => (await directWda('/screenshot', null, timing.remaining(5500))).value });
const requestedProvider = process.env.IOS_AGENT_PROVIDER || 'sdk';
const agentProvider = ['responses','off','auto','sdk'].includes(requestedProvider) ? requestedProvider : 'off';
if (agentProvider!==requestedProvider) console.warn('不支持的 IOS_AGENT_PROVIDER，本次禁用智能接管。');
const recoveryConfig = process.env.IOS_CODEX_MODE === 'script' || process.env.IOS_TRACE_OFFLINE === '1' ? {} : await readRecoveryConfig(tools);
const failedFaults=new Set();
const pendingEntries=new Map();
const attemptedEntries=new Set();
let memory,taskCases,memoryScope;
const execution=executionContext(baseSuite.id,(key,state)=>memory?.write(key,state));
const scheduler=aiScheduler();
const runtime=faultRuntime({request:pageRequest,readRequest:pageRead,mobile:pageMobile,nativeRequest,recovery:()=>recovery,
  enabled:()=>!!session && (startupPassed || !!startupDirector) && !driverTimedOut && !paymentHandoffUnresolved,
  context:execution.current,once:execution.once,resolveWrite:execution.resolveWrite,onException:handleException,onEvidence:captureEvent,
  onReview:(ok,round=2)=>noteLocal(ok?`页面核对 ${round}/2 通过，继续原步骤`:'页面复查 2/2 仍不符合预期，进入异常处理')});

const safe = value => [deviceId, phone, password, phone?.replace(/^(\d{3})(\d{4})(\d{4})$/, '$1 $2 $3')]
  .filter(Boolean).reduce((text, secret) => text.replaceAll(secret, '[redacted]'), String(value));
const progress=terminalProgress({clean:safe});
let leader,business,startupDirector,monitor,sharedAgent;
const proactiveAgent=process.env.IOS_AGENT_PROACTIVE==='1';
const renderFrame=process.env.IOS_AGENT_VISION==='0'?undefined:imageFilter({tools,work});
const navigation=planningDevice({device:borrowedDevice,lease,context:execution.current,log:progress.activity,
  render:renderFrame,
  enabled:()=>!!session && (startupPassed || !!startupDirector) && !driverTimedOut && !paymentHandoffUnresolved});
const xml = value => String(value).replace(/[\u0000-\u0008\u000b\u000c\u000e-\u001f]/g, '').replace(/[&<>"']/g, c => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&apos;' })[c]);

function mobile(command, args = {}, timeout) {
  lease.assertOwner();
  return request('POST', `/session/${session}/execute/sync`, { script: `mobile: ${command}`, args: [args] }, timeout);
}

function beginPage(title, options) {
  stability.invalidate();
  execution.begin(title,options);
  memory?.page(execution.current());
  monitor?.page(execution.current());
  timing.begin(title, options);
  stage = title;
  progress.step(title);
}

function setStage(name, expected) {
  stage = name;
  timing.stage(name, expected);
  progress.step(name);
}

function shouldSettle(){
  const {phase,intent}=execution.current();
  return !driverTimedOut && !paymentHandoffUnresolved && !['manual','handoff','submission'].includes(phase) && intent!=='manual';
}
async function pageRead(method,route,body,timeout=15000){
  if(!shouldSettle() || !currentContext?.startsWith('WEBVIEW') || route!=='/execute/sync' || body?.script?.startsWith('mobile:'))
    return pageRequest(method,route,body,timeout);
  const query=guardedQuery(body);
  return stability.web(()=>deviceCommand(method,route,query,timeout),currentContext,timing.remaining(15000));
}
runtime.request.stableRead=(read,key,timeout=15000)=>stability.confirm(read,key,timing.remaining(timeout));
async function pageRequest(method, route, body, timeout = 15_000) {
  const call=()=>deviceCommand(method,route,body,timeout);
  if(method==='GET' && route==='/source' && shouldSettle() && !currentContext?.startsWith('WEBVIEW'))return stability.native(call,timing.remaining(15000));
  if(method==='POST' && route!=='/elements' && route!=='/context' && !['mobile: getContexts','mobile: activeAppInfo'].includes(body?.script))stability.invalidate();
  return call();
}
async function deviceCommand(method, route, body, timeout = 15_000) {
  lease.assertOwner();
  const maximum = timing.remaining(timeout);
  const start = performance.now();
  let label,failed=true;
  if (/^\/element\/[^/]+\/(click|clear|value)$/.test(route)) {
    const op={click:'点击',clear:'清空',value:'输入'}[route.split('/').at(-1)];
    label=execution.current().pageId==='password-login'?`${stage} · ${op}`:op;
  } else if(route==='/alert/text')label='读取系统弹窗';
  else if(body?.script?.startsWith('mobile:') && body.script!=='mobile: getContexts')label='原生操作';
  else if (route === '/context' && method === 'POST') label = '切换上下文';
  else if (route === '/contexts' || body?.script === 'mobile: getContexts') label = '查找 WebView';
  else if (['/source', '/execute/sync'].includes(route) && !body?.script?.startsWith('mobile:')) label = '读取页面';
  else if (route === '/elements' || route.endsWith('/displayed') || route.endsWith('/enabled')) label = '查询控件';
  try {
    let value;
    try {
      value=await request(method,`/session/${session}${route}`,body,maximum);
    } catch(error) {
      if(method!=='GET' || route!=='/alert/text' || !['TimeoutError','AbortError'].includes(error.name))throw error;
      noteLocal('读取系统弹窗超时，重新查询一次');
      const retry=timing.remaining(10000);
      value=await request(method,`/session/${session}${route}`,body,retry);
    }
    failed=false;
    if (route === '/context' && method === 'POST') currentContext = body.name;
    return value;
  } catch (error) {
    if (['TimeoutError', 'AbortError'].includes(error.name) || error.webdriverError === 'invalid session id') {
      driverTimedOut = true;
      console.warn(`${label ?? '设备命令'}超时或会话失效，操作结果待复核。`);
    }
    throw error;
  } finally {
    monitor?.command(method,route,performance.now()-start,failed);
    if (label) {
      const elapsed=performance.now()-start;
      timing.command(label,elapsed);
      if(elapsed>=3000)console.log(`[慢命令] ${label} · ${(elapsed/1000).toFixed(1)} 秒`);
    }
  }
}

const cleanPageUrl = value => String(value ?? '').replace(/\?[^#]*/g, '').replace(/(#.*?)\?.*/, '$1');

function observePage({ title, url, state }) {
  timing.observe({ title: safe(title ?? ''), url: safe(cleanPageUrl(url)), state: state ? safe(state) : undefined });
}

// Report frames stay local. Never let a capture failure change a business result.
let timeline=[], lastEvent;
function resetFrames(){timeline=[];lastEvent=undefined;}
function frameInfo(reason){
  return {reason,stage:safe(stage),time:new Date().toTimeString().slice(0,8)};
}
async function requireApp(){
  if(!session || !bundleId || paymentHandoffUnresolved || !await borrowedDevice.foreground())
    throw Error('未确认学什么在前台，已跳过截图');
}
async function captureFrame(kind,reason){
  const frame=frameInfo(reason);
  try{
    await requireApp();
    let data;
    try{
      data=(await directWda('/screenshot')).value;
      if(!data || typeof data!=='string')throw Error('空截图');
      frame.source='WebDriverAgent';
    }catch(error){
      if(kind==='event' || driverTimedOut)throw error;
      await requireApp();
      data=await request('GET',`/session/${session}/screenshot`,null,6000);
      frame.source='Appium';
    }
    if(!data || typeof data!=='string')throw Error('空截图');
    await requireApp();
    const folder=join(dirname(report),'evidence');
    await mkdir(folder,{recursive:true});
    const file=`${kind}-${++evidenceId}.png`;
    await writeFile(join(folder,file),Buffer.from(data,'base64'),{mode:0o600});
    frame.screenshot=`evidence/${file}`;
  }catch(error){frame.error=safe(error.message);}
  return frame;
}
async function captureEvent(reason,key=''){
  if(!session || !shouldSettle())return;
  const id=JSON.stringify([stage,reason,key]);
  if(lastEvent===id)return;
  lastEvent=id;
  timeline.push(await timing.exclude(()=>captureFrame('event',reason)));
}
async function finalEvidence(evidence={}){
  const final=await timing.exclude(()=>captureFrame('final','结束页面'));
  const result={...evidence,final,timeline};
  resetFrames();
  return result;
}

async function settledEvidence(evidence,folder){
  if(!shouldSettle() || !startupPassed || lease.busy() || !await borrowedDevice.foreground())return;
  const deadline=performance.now()+15000;
  const initial=currentContext||'NATIVE_APP';
  const api=deviceTools({session,folder,agentOnly:true,initialContext:initial,remaining:()=>deadline-performance.now(),onTimeout:borrowedDevice.timeout});
  await lease.borrow(async()=>{
    try{
      await stableRead(()=>withFrame(api,initial,[],frame=>{
        if(frame.loading)return;
        const key=frame.web?frame.state:nativeReadiness(frame.tree);
        return key && digest([frame.page,key]);
      }),{surface:'失败取证',key:key=>key,report:event=>{evidence.stability=event;}});
      if(!shouldSettle())return;
      await requireApp();
      const pixels=await api.visual('image');
      await requireApp();
      const file=`stable-${++evidenceId}.png`;
      await writeFile(join(folder,file),pixels,{mode:0o600});
      evidence.stableScreenshot=`evidence/${file}`;
      timeline.push({...frameInfo('页面稳定后'),screenshot:evidence.stableScreenshot});
      console.log('[页面稳定] 已保留异常首帧和稳定后的截图');
    }catch(error){
      if(error.code==='RESTORE_FAILED')borrowedDevice.timeout();
      evidence.stability??={status:'unavailable'};
    }
  });
}

async function failureEvidence(screenshotOnly = false) {
  const evidence = { screenshot: '', page: undefined };
  if (!session) return evidence;
  const prefix = `/session/${session}`;
  const frame=await captureFrame('failure','异常首帧');
  timeline.push(frame);
  if(!frame.screenshot)return {...evidence,screenshotError:frame.error};
  evidence.screenshot=frame.screenshot;
  evidence.source=frame.source;
  console.log(`已通过 ${frame.source} 保存失败截图`);
  if(!screenshotOnly)await settledEvidence(evidence,join(dirname(report),'evidence')).catch(()=>{evidence.stability={status:'unavailable'};});
  try {
    if (screenshotOnly || driverTimedOut) return evidence;
    if (currentContext?.startsWith('WEBVIEW')) {
      const page = await request('POST', `${prefix}/execute/sync`, {
        script: 'return {title: document.title, url: location.href};', args: [],
      }, 3000);
      if (page) evidence.page = { title: safe(page.title ?? ''), url: safe(cleanPageUrl(page.url)) };
    } else {
      const source = await request('GET', `${prefix}/source`, null, 3000);
      const label = source?.match(/<XCUIElementTypeNavigationBar\b[^>]*\b(?:name|label)="([^"]+)"/);
      if (label) evidence.page = { title: safe(label[1]) };
    }
  } catch {
    // Preserve the last page observed by the test when the live context cannot be read.
  }
  return evidence;
}

// Called both before unwinding resumable steps and from the terminal catches.
async function handleException(error, options={}) {
  if (!recovery?.exception) return false;
  try {
    const handler=options.signature?recovery.fault:recovery.exception;
    const restored=await handler(error,{...options,capture:async()=>{
      preservedEvidence ??= await failureEvidence(Boolean(options.check));
      return preservedEvidence;
    }});
    // A later failure must not inherit evidence from a recovered step.
    if (restored){preservedEvidence=undefined;await captureEvent('异常恢复后');}
    return restored;
  } catch {console.warn('异常诊断未完成，保留原错误');return false;}
}

const pageTimings = () => timing.snapshot().map(page => ({ ...page, title: safe(page.title), expected: safe(page.expected),
  steps: page.steps.map(step => ({ ...step, label: safe(step.label) })) }));

function pageMobile(command, args = {}, timeout) {
  return pageRequest('POST', '/execute/sync', { script: `mobile: ${command}`, args: [args] }, timeout);
}

async function launchNativeApp({ allowStartupAlert = false, readTree = true } = {}) {
  await pageMobile('terminateApp', { bundleId });
  await pageMobile('launchApp', { bundleId }, 30_000);
  let foreground;
  for (let attempt = 0; attempt < 10; attempt++) {
    foreground = await pageMobile('activeAppInfo');
    if (foreground.bundleId === bundleId) break;
    if (allowStartupAlert && foreground.bundleId === 'com.apple.springboard') {
      const alert = await pageRequest('GET', '/alert/text', null, 5000).catch(error => {
        if (error.webdriverError === 'no such alert') return '';
        throw error;
      });
      if (typeof alert === 'string' && alert.includes('学什么')) return undefined;
    }
    await delay(500);
  }
  if (foreground?.bundleId !== bundleId) throw new Error(`Unexpected foreground app: ${foreground?.bundleId}`);
  if (!readTree) return;
  const source = await pageRequest('GET', '/source', null, 30_000);
  if (!source.includes('XCUIElementTypeApplication')) throw new Error('Native UI hierarchy is missing');
  return source;
}

async function readLegacyAccount(accountIds, allowEnvOverride) {
  if (accountIds.length > 1) throw new Error('该套件引用了多个账号。请按账号拆成独立套件。');
  const [accountId] = accountIds;
  if (allowEnvOverride && (legacyPhone || legacyPassword)) {
    if (!legacyPhone || !legacyPassword) throw new Error('请同时设置测试账号和密码。');
    return { phone: legacyPhone, password: legacyPassword };
  } else if (accountId) {
    let accounts;
    try {
      accounts = JSON.parse(await readFile(accountsFile, 'utf8'));
    } catch (error) {
      if (error.code === 'ENOENT') throw new Error(`请在 .ios-test-accounts.local.json 中配置测试账号 ${accountId}。`);
      if (error instanceof SyntaxError) throw new Error('.ios-test-accounts.local.json 不是有效的 JSON。');
      throw error;
    }
    const account = accounts?.[accountId];
    if (typeof account?.phone !== 'string' || !account.phone.trim() || typeof account?.password !== 'string' || !account.password) {
      throw new Error(`请完善测试账号 ${accountId} 的 phone 和 password。`);
    }
    return { phone: account.phone.trim(), password: account.password };
  }
}

async function readSuiteAccount(cases) {
  const declarations = [...new Set(cases.map(testCase => testCase.account).filter(account => account != null))];
  if (declarations.every(account => typeof account === 'string')) {
    return readLegacyAccount(declarations, true);
  }

  const accounts = [];
  for (const declaration of declarations) {
    let account = declaration;
    if (typeof declaration === 'function') account = await declaration();
    if (typeof declaration === 'string') account = await readLegacyAccount([declaration], false);
    if (typeof account?.phone !== 'string' || !account.phone.trim() ||
        typeof account?.password !== 'string' || !account.password.trim()) {
      throw new Error('请检查用例脚本 account 的 phone 和 password。');
    }
    accounts.push({ phone: account.phone.trim(), password: account.password });
  }

  const [first] = accounts;
  if (accounts.some(account => account.phone !== first.phone || account.password !== first.password)) {
    throw new Error('该套件引用了多个账号。请按账号拆成独立套件，或运行单条用例。');
  }
  return first;
}

async function startDeviceApp() {
  stage = '读取用例仓库的页面操作';
  const { createApp } = await import(pathToFileURL(join(caseRepo, 'app.mjs')));
  if (typeof createApp !== 'function') throw new Error('app.mjs 需要导出 createApp。');
  stage = '读取用例的测试账号';
  const businessCases = suite.cases.filter(testCase => testCase !== suite.startupCase);
  const account = await readSuiteAccount(businessCases.length ? businessCases : suite.cases);
  ({ phone, password } = account ?? (suite.startupCase && await readSuiteAccount([suite.startupCase])) ?? {});
  stage = 'Read IPA metadata';
  const installedOnly = process.argv[2] === '--installed';
  let expected;
  if (!installedOnly) {
    await access(ipa);
    const extractMetadata = String.raw`
import json, plistlib, re, sys, zipfile
with zipfile.ZipFile(sys.argv[1]) as ipa:
    entries = [entry for entry in ipa.namelist() if re.fullmatch(r'Payload/[^/]+\.app/Info\.plist', entry)]
    if len(entries) != 1:
        raise ValueError('Expected one top-level app Info.plist in the IPA')
    info = plistlib.loads(ipa.read(entries[0]))
    print(json.dumps({key: info.get(key) for key in ('CFBundleIdentifier', 'CFBundleShortVersionString', 'CFBundleVersion')}))
`;
    const { stdout: metadata } = await exec('/usr/bin/python3', ['-c', extractMetadata, ipa], { timeout: 15_000 });
    expected = JSON.parse(metadata);
    if (expected.CFBundleIdentifier !== bundleId || !expected.CFBundleVersion || !expected.CFBundleShortVersionString) {
      throw new Error('IPA is not a valid GSLearnwhat build');
    }
  }
  stage = '识别 USB 真机';
  const devices = await wiredDevices();
  if (devices.length === 0) throw new Error('未识别到 USB 连接的 iPhone 或 iPad。请解锁设备并确认已信任这台 Mac。');
  if (devices.length > 1) throw new Error(`检测到 ${devices.length} 台 USB 真机。请只保留本次要测试的一台设备。`);
  const [device] = devices;
  if (preparedDevice && preparedDevice !== device.hardwareProperties.udid) throw new Error('本轮测试设备已更换，请重新开启一轮测试。');
  deviceId = device.hardwareProperties.udid;
  if (!deviceId) throw new Error('无法读取真机标识，请检查设备是否已与 Mac 配对。');
  console.log(`测试设备 ${device.hardwareProperties.deviceType} · ${device.deviceProperties?.osVersionNumber ?? '系统版本未知'}`);

  driverTimedOut = false;
  session = await driver.start({ deviceId, interactive:interactive || Boolean(leader), hybrid: baseSuite.hybrid===true || ['after-class-homework','parent-payment'].includes(baseSuite.id) || suite.id.startsWith('case:hw-'),
    onStage(value) { stage = value; if (value === 'Start WebDriverAgent') console.log(value); } });

  stage = '核对真机已安装版本';
  const versionKeys = ['CFBundleShortVersionString', 'CFBundleVersion'];
  const getInstalled = async () => (await mobile('listApps', { returnAttributes: versionKeys }))[bundleId];
  const matchesIPA = installed => versionKeys.every(key => String(installed?.[key] ?? '') === String(expected[key] ?? ''));
  let installed = await getInstalled();
  if (installedOnly) {
    if (!installed) throw Error('测试设备尚未安装学什么');
    expected = installed;
  }
  const version = `${expected.CFBundleShortVersionString}, ${expected.CFBundleVersion}`;
  if (installedOnly || matchesIPA(installed) && (installedOnce || process.env.IOS_SMOKE_FORCE_INSTALL !== '1')) {
    console.log(`iPad/iPhone 已安装所选版本，跳过安装（${version}）`);
  } else {
    stage = 'Install the IPA';
    console.log(`${stage} (${version}，${Math.round((await stat(ipa)).size / 1024 ** 2)} MiB)`);
    const installStarted = Date.now();
    await mobile('installApp', { app: ipa, checkVersion: false, timeoutMs: 180_000 }, 200_000);
    console.log(`IPA 安装完成（${((Date.now() - installStarted) / 1000).toFixed(1)} 秒）`);
    stage = 'Verify the installed build';
    installed = await getInstalled();
    if (!matchesIPA(installed)) {
      throw new Error(`预期 ${version}，真机安装版本为 ${installed?.CFBundleShortVersionString ?? '无'} / ${installed?.CFBundleVersion ?? '无'}`);
    }
  }

  buildInfo = { device: device.hardwareProperties.deviceType, os: device.deviceProperties?.osVersionNumber,
    version: installed.CFBundleShortVersionString, build: installed.CFBundleVersion };
  if(leader && phone && buildInfo.build){
    const scope=digest([phone,buildInfo.version,buildInfo.build]);
    if(memoryScope && scope!==memoryScope)throw Error('账号或构建发生变化，停止当前任务');
    memoryScope=scope;
  }
  installedOnce = true;
  let screenReader;
  const app = createApp({
    now: timing.now, preferFirstStudent:baseSuite.preferFirstStudent===true || baseSuite.id==='parent-payment', firstStudent: baseSuite.id === 'after-class-homework' || suite.id.startsWith('case:hw-'),
    request:runtime.request, mobile:runtime.mobile, nativeRequest:runtime.nativeRequest,
    phone, password, beginPage, setStage, observePage,
    locator: { resolve: resolveTarget, recognize, note: noteLocal,
      startupDecision:(action,state)=>startupDirector && timing.pause(()=>startupDirector.startup(action,state)),
      async reviewLogin(parse,applied){
        if(!driver.alive() || !session || paymentHandoffUnresolved)return;
        const original=session;
        const result=await timing.pause(()=>reviewLogin({parse,applied,bundleId,read:(route,body,timeout)=>{
          lease.assertOwner();
          return request(body?'POST':'GET',`/session/${original}${route}`,body,timeout);
        }}));
        if(result && session===original && driver.alive()){driverTimedOut=false;return result;}
      },
      async confirmSession() {
      if (await request('GET', `/session/${session}/context`, null, 5500) !== 'NATIVE_APP') throw Error('未确认原生会话');
      driverTimedOut = false;
    }, async preserve() {
      preservedEvidence ??= await failureEvidence(true);
    } },
    readScreenText: async () => {
      const screenshot = await pageRequest('GET', '/screenshot', null, 30_000);
      const image = join(work, 'order-screen.png');
      await writeFile(image, Buffer.from(screenshot, 'base64'));
      try {
        if (!screenReader) {
          const binary = join(work, 'read-screen-text');
          await exec('/usr/bin/xcrun', ['swiftc', '-module-cache-path', join(tools, 'swift-module-cache'),
            join(caseRepo, 'read-screen-text.swift'), '-o', binary], { timeout: timing.remaining(90_000) });
          screenReader = binary;
        }
        const { stdout } = await exec(screenReader, [image], { timeout: timing.remaining(30_000) });
        return stdout;
      } catch (error) {
        const detail = String(error.stderr ?? '').trim().slice(-1400);
        throw new Error(`截图文字识别${screenReader ? '执行' : '编译'}失败：${error.killed ? '超时' : detail || error.code || error.message}`,
          { cause: error });
      }
    },
  });
  if (!suite.startupCase && typeof app.prepareForBusinessTests !== 'function') {
    throw new Error('用例仓库缺少启动和登录准备流程，请更新仓库后重试。');
  }
  return runtime.instrument(app);
}

let app;
const secondsSince = time => ((Date.now() - time) / 1000).toFixed(3);

function describeFailure(error) {
  if(['TASK_CHOICE','TASK_MEMORY'].includes(error.code))return safe(`检查任务断点: ${error.message}`);
  const message = safe(`${stage}: ${error.message}`);
  if (stage !== 'Start WebDriverAgent') return message;
  const xcodeErrors = driver.log().split('\n').filter(line => line.includes('[Xcode]')
    && /error:|unable to find|ineligible|timed out|locked/i.test(line)).slice(-6);
  const detail = safe(xcodeErrors.map(line => line.replace(/^.*?\[Xcode\]\s*/, '').trim()).join(' · '));
  return detail ? `${message} · Xcode 诊断：${detail}` : message;
}

async function stopDeviceApp() {
  app = undefined;
  session = undefined;
  wdaSession = undefined;
  currentContext = undefined;
  await driver.stop(driverTimedOut);
}

async function reconnect() {
  console.log('上一次设备命令未正常结束，重建 Appium 会话。');
  await stopDeviceApp().catch(() => console.warn('旧会话未响应，已关闭本轮 Appium 进程。'));
  app = await startDeviceApp();
}

async function resetForCase() {
  let rebuilt = false;
  if (!app || !driver.alive() || driverTimedOut) {
    await reconnect();
    rebuilt = true;
  }
  // Only retry the reset before any business action, never rerun a submission.
  const reset = async () => {
    beginPage('重启 App', { timeout: 60_000, expected: '进入业务用例起始页' });
    setStage('切回原生界面');
    await pageRequest('POST', '/context', { name: 'NATIVE_APP' }, 5000);
    setStage('重启 App 并复用已验证的登录状态');
    await launchNativeApp({ readTree: false });
  };
  try { await reset(); } catch (error) {
    if (rebuilt || !driverTimedOut) throw error;
    await reconnect();
    await reset();
  }
}

async function runCase(testCase,mode) {
  const cases=suite.cases.filter(item=>item!==suite.startupCase);
  progress.start(testCase,cases.length?cases:suite.cases,(attempts.get(testCase.id)??0)+1);
  let outcome='失败';
  try {
    const offset=results.length;
    const passed=await executeTestCase(testCase,mode);
    for(const result of results.slice(offset)){
      if(result.kind==='startup')continue;
      result.caseId=testCase.id;
      result.kind=testCase.learned?.discovery?'exploration':testCase.learned && !testCase.continuation?'navigation':'business';
    }
    outcome=passed?'通过':results.at(-1)?.skipped?'跳过':'失败';
    return passed;
  } finally {
    leader?.end(testCase.id,outcome);
    progress.end(outcome);
  }
}

async function executeTestCase(testCase, mode = process.env.IOS_CODEX_MODE || 'auto') {
  timing.clear();
  const attempt = (attempts.get(testCase.id) ?? 0) + 1;
  attempts.set(testCase.id, attempt);
  const title = attempt === 1 ? testCase.title : `${testCase.title}（第 ${attempt} 次）`;
  execution.reset(testCase.id);
  const branch=testCase.learned;
  const checks=[],snapshotsForCase=snapshots();
  const scriptContext=await caseScript(testCase,caseRepo);
  runtime.request.captureSnapshot=snapshotsForCase.capture;
  let trace,activeStep,taskRequirements,analysisResult,assertionRecord,assertionScreen;
  const director=mode==='replay' || branch?.discovery?undefined:leader;
  if(!director)business?.begin(testCase);
  monitor=(director || sharedAgent && mode==='recovery')?runMonitor():undefined;
  const directRecords=[];
  const canHandOff=()=>!!session && execution.current().caseId===testCase.id;
  const direct=sharedAgent && mode!=='script'?directHandoff({
    shared:sharedAgent,device:borrowedDevice,lease,timing:{exclude:timing.exclude,invalidate:stability.invalidate},
    context:execution.current,enabled:canHandOff,scheduler,tools,work,
    progress:()=>monitor?.snapshot(execution.ledger())??{
      writes:Object.entries(execution.ledger()).map(([action,status])=>({action,status}))},
    script:()=>scriptContext,
    record:entry=>{
      directRecords.push(entry);
      for(const action of entry.actions??[])if(action.before && action.after)director?.transition(action);
    },goal:cleanEvidence(testCase.title),log:progress.activity,
  }):undefined;
  const beforeTool=director?async step=>{
    activeStep={action:step.action,expected:step.expect,prior:activeStep?.prior};
    const inline=proactiveAgent && direct && (await sharedAgent.connect()).direct;
    const selected=proactiveAgent?await director.before({...step,noExplore:!!branch||!!inline},{...(!inline?navigation:{}),ledger:execution.ledger,pause:timing.pause}):step.action;
    activeStep.action=selected;
    activeStep.expected=step.options?.find(s=>s.action===selected)?.expect??step.expect;
    if(!proactiveAgent){
      business?.step(selected);
      memory?.tool(selected,step.barrier);
    }
    const chosen=step.options?.find(s=>s.action===selected)??step;
    monitor.start({...step,...chosen,action:selected,expect:activeStep.expected});
    return selected;
  }:undefined;
  const afterTool=(action,evidence)=>{
    monitor?.complete(action,evidence);
    director?.complete(action,evidence);
  };
  const startup = suite.startupCase;
  const startupOnly = testCase === startup;
  const prepareStarted = Date.now();
  let input;
  let pilot;
  replayOffline = false;
  localEvents = [];
  resetFrames();
  preservedEvidence = undefined;
  recovery = undefined;
  async function finishPilot(passed) {
    if (pilot) return pilot.finish(passed);
    const summary = recovery ? await recovery.finish(passed) : { calls: 0, tokens: 0 };
    if(directRecords.length){
      summary.direct=directRecords;
      for(const entry of directRecords){summary.calls+=entry.calls;summary.tokens+=entry.tokens??0;}
    }
    if(checks.length)summary.verification=checks;
    const history=snapshotsForCase.read();
    if(history.length)summary.snapshots=history;
    if(director){
      const decisions=director.take();
      summary.planning=decisions;
      summary.monitor=monitor.snapshot(execution.ledger());
      if(assertionRecord)summary.assertionReview=assertionRecord;
      summary.coverage=director.coverage();
      if(memory)summary.memory=structuredClone(memory.context());
      summary.calls+=decisions.length;
      summary.tokens+=decisions.reduce((n,d)=>n+(d.tokens??0),0);
    }
    if(business)summary.business={...await business.report(),analysis:analysisResult};
    if(summary.agent) {
      summary.agent.writes=execution.ledger();
      summary.agent.operations=execution.operations();
      if(!branch && !startupOnly && !driverTimedOut && !paymentHandoffUnresolved){
        for(const entry of summary.agent.pendingExplorations??[]){
          if(attemptedEntries.has(entry.anchor) || pendingEntries.has(entry.anchor))continue;
          pendingEntries.set(entry.anchor,{...entry,source:testCase});
          console.log(`[自主探索] 已排队 ${entry.topic}，本轮结束时独立验证`);
        }
      }
      const budget=summary.agent.budget;
      console.log(`本轮已知用量 ${budget.tokens}/${budget.limit??'不限'} tokens，跳过重复联网 ${budget.avoided} 次`);
    }
    if (trace) {
      trace.calls = summary.calls;
      trace.tokens = summary.tokens;
      for (const warning of trace.warnings) console.warn(warning);
      console.log(`${trace.result ?? '未生成新路径'} · ${trace.path ?? trace.failedAt ?? ''}`);
    }
    if(directRecords.length)console.log(`主 Agent 直控 ${directRecords.length} 次，设备操作 ${directRecords.reduce((n,r)=>n+(r.actions?.length??0),0)} 次`);
    if (summary.agent?.records.length || summary.agent?.diagnostics?.length) console.log(`联网接管及诊断 ${summary.agent.attempts} 次，本地恢复回放 ${summary.agent.replays} 次，原断言通过 ${summary.agent.restored} 次`);
    console.log(`AI 回合 ${summary.calls} 次，已知用量 ${summary.tokens} tokens${summary.agent?.unknownUsage ? '（部分请求用量未知）' : ''}`);
    return { recovery: { ...summary, events: [...localEvents, ...(summary.events ?? [])] }, trace };
  }
  try {
    progress.step('准备测试数据');
    input = await testCase.prepare?.();
  } catch (error) {
    await direct?.run('exception',{detail:{failure:'prepare',message:safe(error.message)}}).catch(()=>{});
    const skipped = safe(`测试数据未就绪：${error.message}`);
    console.error(`跳过 ${title} · ${skipped}`);
    results.push({ title, skipped, time: secondsSince(prepareStarted),codex:director||directRecords.length?await finishPilot(false):undefined });
    process.exitCode = 1;
    return false;
  }

  if (testCase.id === 'hw-01' && mode === 'replay') {
    try {
      pilot = await createPilot({ mode, caseRepo, work, reportDir: dirname(report), attempt, redact: safe });
    } catch (error) {
      const message = safe(error.message);
      console.error(`阻塞 ${title} · ${message}`);
      results.push({ title, skipped: message, time: secondsSince(prepareStarted) });
      process.exitCode = 1;
      return false;
    }
  } else if (mode !== 'script') {
    const {goals,requirements}=await suiteGoals(caseRepo,baseSuite.id,[baseSuite.title,testCase.title,...baseSuite.cases.map(c=>c.title)]);
    taskRequirements=requirements;
    recovery=await runnerRecovery({id:testCase.id,suite:baseSuite.id,scheduler,failedFaults,caseRepo,lease,timing,device:borrowedDevice,
      discoverOnSuccess:proactiveAgent && (!direct || !director),
      onTransition:director?.transition,
      diagnose:direct || director && !branch?async item=>{
        if(assertionRecord?.classification && !direct)return assertionRecord.classification;
        progress.activity(`[异常接管] ${item.reason} · 按当前设备状态开放已授权能力`);
        const snapshot=monitor?.snapshot(execution.ledger());
        const canControl=canHandOff();
        const detail={failure:item.reason,message:cleanEvidence(safe(item.error?.message)),review:assertionRecord,monitor:snapshot};
        if(direct && canControl && canHandOff()){
          const probe=runtime.readProbe(item.error)??(typeof testCase.resumeWhen==='function'?
            ()=>runtime.request.confirmPage(()=>testCase.resumeWhen(app,input,execution.info({activeStep}))):undefined);
          await direct.run('incident',{detail,probe});
          return 'INSUFFICIENT_EVIDENCE';
        }
        if(!direct && canControl){
          const tools=planningDevice({device:borrowedDevice,lease,context:execution.current,render:renderFrame,log:progress.activity,
            enabled:()=>!!session && !driverTimedOut && !paymentHandoffUnresolved && !Object.values(execution.ledger()).includes('unknown')});
          analysisResult=await director.incident({...tools,...detail,screen:assertionScreen});
        }else if(direct)return 'DEVICE_UNAVAILABLE';
        else if(director)analysisResult=await director.analyze(detail);
        return analysisResult;
      }:undefined,
      visualFallback:!direct && director && !branch && navigation.autoObserve?
        options=>director.recover({...navigation,...options,step:activeStep?.action}):undefined,
      log:progress.activity,entries:learnedEntries,branch,titles:goals,requirements,accountScope:()=>phone?digest(['ios',phone]):undefined,
      offline:!!branch && !branch.discovery || process.env.IOS_TRACE_OFFLINE==='1',
      connect:sharedAgent?.connect,
      config:{...recoveryConfig,direct,sharedConnect:sharedAgent?.connect,business,mode:director?'sdk':agentProvider,sdkMs:process.env.IOS_AGENT_SDK_TIMEOUT_MS,image:process.env.IOS_AGENT_IMAGE==='1'},
      info:()=>{
        const steps=(testCase.source??testCase).plan?.(app,input)??[];
        const next=steps.findIndex(step=>step.action===activeStep?.action)+1;
        return {...execution.info({activeStep,build:buildInfo?.build,origin:replayOffline?'replay':'script'}),
          monitor:monitor?.snapshot(execution.ledger()),
          remaining:monitor?.snapshot().remaining??steps.slice(next,next+6).map(step=>step.action)};
      }});
  }

  if(recovery && !branch){
    // No model, screenshot or extra device request on a passing predicate.
    recovery.interaction=async(tree,dismissed)=>{
      if(lease.busy() || !shouldSettle())return false;
      const enabled=()=>(startupPassed || !!startupDirector) && shouldSettle() && execution.current().caseId===testCase.id &&
        !Object.values(execution.ledger()).includes('unknown');
      if(!enabled())return false;
      if(currentContext==='NATIVE_APP' && /<XCUIElementTypeAlert\b[^>]*visible="true"/.test(tree??'')){
        noteLocal('预期交互：检测到原生弹窗');
        return timing.pause(()=>lease.borrow(async()=>{
          if(!await borrowedDevice.foreground())return false;
          const readAlert=async()=>{
            const message=await pageRequest('GET','/alert/text',null,4000);
            const labels=await pageMobile('alert',{action:'getButtons'},4000);
            return {message,count:labels.length,label:labels[0]};
          };
          try{
            const dialog=await readAlert();
            const key=digest(dialog);
            if(!informational(dialog) || !enabled() || dismissed.has(key))return false;
            const fresh=await readAlert();
            if(!informational(fresh) || fresh.label!==dialog.label || fresh.message!==dialog.message || !await borrowedDevice.foreground())return false;
            dismissed.add(key);
            await pageMobile('alert',{action:'accept',buttonLabel:fresh.label},5000);
            noteLocal('预期交互：已关闭原生信息提示，重新核对原步骤');return true;
          }catch(error){if(error.webdriverError==='no such alert')return true;throw error;}
        }));
      }
      if(!stability.modal(currentContext))return false;
      const local=assertionDevice({device:borrowedDevice,lease,context:execution.current,enabled});
      return timing.pause(async()=>{
        const frame=await local.capture();
        if(!frame?.modal)return false;
        noteLocal('预期交互：发现页面弹窗，暂停当前查找');
        if(!frame.canDismiss || dismissed.has(frame.state))return false;
        dismissed.add(frame.state);
        const closed=await local.dismiss(frame.state);
        if(closed){stability.invalidate();noteLocal('预期交互：已关闭信息提示，重新核对原步骤');}
        return closed;
      });
    };
  }
  // Only local adapters can read full frames. Never expose the tree, unrelated
  // card text, or an arbitrary device command to a model or the evidence log.
  runtime.request.orderKey=business?.orderKey;
  runtime.request.createdOrder=business?.createdOrder;
  runtime.request.verificationSession=options=>verificationSession({...options,record:entry=>checks.push(entry)});
  runtime.request.scanList=async({allowedPage,extract,stopWhen,rewind})=>{
    const enabled=()=>!!session && startupPassed && execution.current().caseId===testCase.id &&
      execution.current().intent==='observe' && !driverTimedOut && !paymentHandoffUnresolved &&
      !Object.values(execution.ledger()).includes('unknown');
    const device=assertionDevice({device:borrowedDevice,lease,context:execution.current,enabled,allowedPage,scanning:true});
    try{return await scanList({device,extract,stopWhen,rewind,timeoutMs:timing.remaining(60000)});}
    finally{stability.invalidate();}
  };
  // The order oracle may gather additional evidence without replaying checkout.
  runtime.request.reviewAssertion=director && !branch && business?async({allowedPage,assess,recheck,sourceHints=[]})=>{
    const eligible=()=>startupPassed && !driverTimedOut && !paymentHandoffUnresolved &&
      execution.current().caseId===testCase.id && execution.current().stepId==='pending-orders-after' &&
      ['pending','confirmed'].includes(execution.ledger()['place-order']) && !Object.values(execution.ledger()).includes('unknown');
    if(assertionRecord || !eligible() || lease.busy() || (direct && !needsHandoff('assertion',{check:checks.at(-1)})))return false;
    await captureEvent('待付款断言复核前');
    assertionRecord={kind:'orders',result:'unverified',frames:[],decisions:[]};
    const device=assertionDevice({device:borrowedDevice,lease,context:execution.current,enabled:eligible,render:renderFrame,allowedPage});
    progress.activity('[断言复核] 重新读取待付款订单及脱敏画面，核对原断言');
    if(direct){
      const probe=async()=>{
        if(!eligible() || currentContext!=='NATIVE_APP')return false;
        const tree=await nativeRequest('/source');
        if(!allowedPage(tree))return false;
        const {summary,proof}=assess({tree,lines:[],scrolled:true});
        if(proof)assertionRecord.frames.push({...summary,visual:false,ocrLines:0});
        return proof;
      };
      const trace=await direct.run('assertion',{probe,detail:{monitor:monitor.snapshot(execution.ledger()),
        check:checks.at(-1),snapshots:snapshotsForCase.read(),sourceHints,
        objective:'Inspect the target and other evidence including order details. Return to the order list with the matching card visible before yielding.'}});
      assertionRecord.decisions.push('direct-device');
      if(!trace || !eligible())return false;
      if(trace.goalReached){assertionRecord.result='verified';return true;}
      const frame=await device.capture();
      if(!frame){assertionRecord.classification='INSUFFICIENT_EVIDENCE';return false;}
      const {summary,proof}=assess({...frame,scrolled:true});
      assertionRecord.frames.push({...summary,visual:!!frame.image,ocrLines:frame.lines.length});
      if(proof){assertionRecord.result='verified';return true;}
      assertionRecord.classification='INSUFFICIENT_EVIDENCE';
      return false;
    }
    try {
      return await timing.pause(()=>reviewAssertion({device,assess,recheck,record:assertionRecord,log:progress.activity,
        query:async()=>{
          const sourceCounts=[],excerpts=[];
          let links={};
          for(const [scope,keyword] of [['network','Order'],['logs','Order'],...sourceHints.slice(0,6)]){
            const result=await business.query({scope,keyword}).catch(()=>undefined);
            if(result?.correlations)links=result.correlations;
            if(['ios','h5','cases'].includes(scope))for(const hit of result?.results?.slice(0,4)??[]){
              if(hit.path && hit.text)excerpts.push({scope,path:hit.path,line:hit.line,text:hit.text,revision:hit.revision});
            }
            sourceCounts.push({scope,count:result?.results.length??0});
          }
          assertionRecord.sources=sourceCounts;assertionRecord.orderInList=links.orderInList??'unknown';
          return {...links,sourceCounts,excerpts};
        },
        decide:async options=>{
          assertionScreen={image:options.image,summary:options.screen};
          const decision=await director.reviewEvidence({...options,evidence:{...options.evidence,snapshots:snapshotsForCase.read()},monitor:monitor.snapshot(execution.ledger())});
          if(decision.startsWith('classify:')){
            analysisResult=decision.slice(9);
            assertionRecord.classification=analysisResult;
          }
          return decision;
        }
      }));
    } catch {noteLocal('订单复核未完成，保留原始断言失败');return false;}
  }:undefined;
  if(!direct && proactiveAgent && director && recovery && !branch && process.env.IOS_AGENT_EXPLORE!=='0'){
    recovery.planCoverage=(step,state)=>timing.pause(()=>director.explore({...navigation,step,state,ledger:execution.ledger}));
  }
  const reuseStartup = startupPassed && !startupOnly;
  if(director){
    try {
      await director.begin(testCase,{requirements:taskRequirements,startup:!reuseStartup});
    }catch(error){
      const codex=await finishPilot(false);
      results.push({title,skipped:safe(error.message),time:secondsSince(prepareStarted),codex});
      process.exitCode=1;
      return false;
    }
  }
  if (!reuseStartup) {
    const startupStarted = Date.now();
    const startupTitle = startupOnly ? title : `本轮前置 · ${startup?.title ?? 'iOS 启动与登录'}`;
    try {
      if (!app) app = await startDeviceApp();
      if(director && !memory && taskCases && memoryScope){
        openMemory(taskCases);
        memory.begin(testCase.id);
      }
      beginPage('启动 App 并准备登录', { timeout: 90_000, expected: '首页或登录页' });
      console.log(`运行 ${startupTitle}`);
      await pageRequest('POST', '/context', { name: 'NATIVE_APP' }, 30_000);
      const initialTree = await launchNativeApp({ allowStartupAlert: true });
      const prepare = () => startup ? startup.run(app, { initialTree }) : app.prepareForBusinessTests({ initialTree });
      startupDirector=director;
      try {
        if (pilot) {
          await pilot.run('startup', startupController(prepare), '核对启动后的隐私、系统授权与登录，使用运行器的本机登录工具。');
        } else await prepare();
      } finally {startupDirector=undefined;}
      startupPassed = true;
      preparedDevice = deviceId;
      results.push({ kind:'startup', title: startupTitle, time: secondsSince(startupStarted), pages: pageTimings(),
        evidence:await finalEvidence(),codex: startupOnly ? await finishPilot(true) : undefined });
      console.log(`用例通过 ${startupTitle}`);
    } catch (error) {
      if(['TASK_MEMORY','TASK_CHOICE'].includes(error.code))throw error;
      const failure = describeFailure(error);
      await handleException(error,{startup:true});
      console.error(failure);
      const time = secondsSince(startupStarted);
      const pages = pageTimings();
      const codex = await finishPilot(false).catch(error => console.error(safe(`无法保存 Codex 轨迹：${error.message}`)));
      results.push({ kind:'startup', title: startupTitle, failure, time, pages, evidence: await finalEvidence(preservedEvidence ?? await failureEvidence()), codex });
      if (!startupOnly) {
        console.error(`跳过 ${title} · 启动与登录检查失败`);
        results.push({ title, skipped: '启动与登录检查失败', time: '0' });
      }
      process.exitCode = 1;
      if (!app || error.webdriverError === 'invalid session id' || !driver.alive()) {
        await stopDeviceApp().catch(error => console.error(safe(`清理设备会话失败：${error.message}`)));
      }
      return false;
    }
    if (startupOnly) return true;
    timing.clear();
  }

  const caseStarted = Date.now();
  setStage(testCase.title);
  progress.step('开始业务验证');
  try {
    if ((mode === 'agent-owned' || process.env.IOS_AGENT_CASE === '1') && sharedAgent) {
      if (reuseStartup) await resetForCase();
      const autonomousScript = await caseScript(testCase, caseRepo);
      const verifyAgentOwnedCase = async () => {
        if (typeof testCase.resumeWhen === 'function') {
          return Boolean(await testCase.resumeWhen(app, input, execution.info({ activeStep })));
        }
        if (typeof testCase.verify === 'function') {
          return Boolean(await testCase.verify(app, input, execution.info({ activeStep })));
        }

        // A small host-side fallback keeps simple cases independently verifiable
        // even when their declarative module predates the verify hook. The model
        // report is never used as the verdict.
        const nativeTree = await nativeRequest('/source').catch(() => '');
        const webText = currentContext?.startsWith('WEBVIEW')
          ? await pageRequest('POST', '/execute/sync', {
              script: 'return document.body?.innerText || document.documentElement?.innerText || ""',
              args: [],
            }).then(value => String(value ?? '')).catch(() => '')
          : '';
        const screen = `${nativeTree}\n${webText}`;
        if (testCase.id === 'open-orders') {
          return /(?:name|label)="我的订单"/.test(screen)
            && /(?:name|label)="(?:待付款|待支付)"/.test(screen)
            && /(?:name|label)="已退费"/.test(screen);
        }
        if (testCase.id === 'pending-orders') {
          return /(?:name|label)="(?:待付款|待支付)"/.test(screen)
            && (/您还没有待付款订单/.test(screen) || /(?:name|label)="立即支付"/.test(screen));
        }
        return false;
      };
      const autonomous = await runAutonomousCase({
        shared: sharedAgent, device: borrowedDevice, testCase, fixture: input,
        script: autonomousScript, requirements: taskRequirements ?? [],
        goal: process.env.IOS_AGENT_GOAL || testCase.title, caseRepo,
        verify: verifyAgentOwnedCase,
        log: progress.activity,
      });
      const evidence = await finalEvidence();
      const codex = await finishPilot(autonomous.passed);
      results.push({ title, time: secondsSince(caseStarted), pages: pageTimings(), evidence, codex,
        agentOwned: true, agentExplanation: autonomous.explanation });
      if (autonomous.passed) console.log(`用例通过 ${title} · Agent-owned Tapwright Session`);
      else console.error(`用例未通过或未确认 ${title} · Agent-owned Tapwright Session`);
      return autonomous.passed;
    }
    if (reuseStartup) {
      await resetForCase();
      if (pilot) await pilot.run('startup', startupController(async () => {}), '复用本轮已完成的启动检查');
    } else beginPage('业务用例起始页', { expected: testCase.title });
    setStage(testCase.title);
    if(branch) {
      if(director)await beforeTool({action:'replay-navigation',expect:'verified-destination'});
      setStage('独立回放已发现分支');
      const parent=testCase.source;
      const baseline=await runtime.runBranch(branch,async()=>{
        if(!parent.plan)return parent.run(app,input);
        for(const step of parent.plan(app,input)){
          if(step.barrier)throw Error('到达不可重复的业务操作，停止分支回放');
          activeStep={action:step.action,expected:step.expect};
          await step.run(input);
        }
      });
      afterTool('replay-navigation');
      if(testCase.continuation) {
        if(director)await beforeTool({action:'run-continuation',barrier:true,expect:'business-verified'});
        setStage('执行已验证入口的公共业务流程');
        await validateContinuation(caseRepo,testCase,app,input,baseline);
        afterTool('run-continuation');
      }
    } else if (pilot) {
      if (!app.afterClassHomework?.createRequiredPilot) throw new Error('请将用例仓库更新到支持 HW-01 Codex 试点的版本。');
      await pilot.run('business', app.afterClassHomework.createRequiredPilot(input),
        '按用例进入自我巩固，拍一张照片且只提交一次，确认返回原讲次，随拍未识别时显示原练习还未提交，点击左上角返回。');
    } else if(director && testCase.agentTools){
      await runTools(testCase.agentTools(app,input),{beforeTool,afterTool,input});
    } else if (testCase.plan && mode !== 'script' && process.env.IOS_TRACE_MODE !== 'off') {
      trace = {};
      const choosePath=director && proactiveAgent?(origin,steps)=>timing.pause(()=>director.path(origin,steps)):undefined;
      await executeCase({ beforeTool,afterTool,choosePath,repo: caseRepo, platform: 'ios', testCase, fixture: input, app: () => app,
        reset: resetForCase, onStep: step=>{activeStep=step;}, offline: value => { replayOffline = value; }, report: trace, mode: process.env.IOS_TRACE_MODE });
    } else if(director){
      const steps=testCase.plan?.(app,input)??[{action:'run-case',expect:'case-assertions',run:()=>testCase.run(interruptibleApp(app,{beforeTool,afterTool}),input)}];
      await runTools(steps,{beforeTool,afterTool,input});
    } else await testCase.run(app, input);
    const evidence=await finalEvidence();
    const codex = await finishPilot(true);
    if (codex?.script) console.log(`已保存${mode === 'replay' ? '真机验证版' : '候选回归脚本'} ${codex.script}`);
    results.push({ title, time: secondsSince(caseStarted), pages: pageTimings(), evidence, codex });
    console.log(`用例通过 ${title}`);
    return true;
  } catch (error) {
    const message = describeFailure(error);
    if (error.code==='IOS_OPTIONAL_ABSENT' || branch?.discovery && !driverTimedOut && !paymentHandoffUnresolved && error.code!=='IOS_PAYMENT_HANDOFF') {
      await handleException(error);
      const codex=await finishPilot(false);
      console.log(`跳过 ${title} · ${message}`);
      results.push({title,skipped:message,optional:true,time:secondsSince(caseStarted),pages:pageTimings(),evidence:await finalEvidence(),codex});
      return false;
    }
    if (error.code==='IOS_PAYMENT_HANDOFF') {
      paymentHandoffUnresolved=true;
      preservedEvidence={screenshotError:'支付跳转或人工返回未确认，不采集外部 App 画面'};
      await handleException(error);
    } else {
      await handleException(error);

    }
    const skipped = ['IOS_TEST_BLOCKED', 'IOS_CODEX_BLOCKED'].includes(error.code);
    console.error(skipped ? `跳过 ${title} · ${message}` : message);
    const time = secondsSince(caseStarted);
    if(preservedEvidence?.screenshot && !preservedEvidence.stableScreenshot && !preservedEvidence.stability){
      await settledEvidence(preservedEvidence,join(dirname(report),'evidence')).catch(()=>{preservedEvidence.stability={status:'unavailable'};});
    }
    const pages = pageTimings();
    const codex = await finishPilot(false).catch(error => console.error(safe(`无法保存 Codex 轨迹：${error.message}`)));
    const category=driverTimedOut || error.webdriverError==='invalid session id'?'environment':
      error.code==='EVIDENCE_INCOMPLETE'?'inconclusive':
      ['ERR_ASSERTION','HW_TOPIC_UNRECOGNIZED'].includes(error.code)?'business':
      error.code==='IOS_PAYMENT_HANDOFF'?'handoff':error.code==='OPERATION_FEEDBACK'?'feedback':'execution';
    results.push({ title,category, [skipped ? 'skipped' : 'failure']: message, time, pages, evidence: await finalEvidence(preservedEvidence ?? await failureEvidence()), codex });
    process.exitCode = 1;
    if (error.webdriverError === 'invalid session id' || !driver.alive()) {
      await stopDeviceApp().catch(error => console.error(safe(`清理设备会话失败：${error.message}`)));
    }
    return false;
  }
}

function printSuiteMenu(cases) {
  console.log(`\n${suite.title}`);
  cases.forEach((testCase, index) => {
    const code = testCase.id.toUpperCase();
    const title = testCase.title.startsWith(`${code} `) ? testCase.title.slice(code.length + 1) : testCase.title;
    console.log(`  ${index + 1}. [${code}] ${title}`);
  });
  if (process.env.IOS_CODEX_MODE!=='script' && cases.some(testCase => testCase.id === 'hw-01')) console.log('  HW-01 replay  回放旧版候选脚本（如已有）');
}

// Run deferred discovery only from a clean start. runBranch fences every
// prefix write and stops the parent before its business actions.
async function drainExploration() {
  for(const [anchor,{source,topic}] of pendingEntries){
    if(paymentHandoffUnresolved || driverTimedOut || !startupPassed || !app)break;
    const budget=scheduler.summary();
    if((budget.limit!==null && budget.tokens>=budget.limit) || !recoveryConfig.key || process.env.IOS_TRACE_OFFLINE==='1')break;
    pendingEntries.delete(anchor);attemptedEntries.add(anchor);
    if(learnedEntries.some(e=>e.anchor===anchor && e.status!=='INVALID'))continue;
    const learned={anchor,discovery:true,source:source.id};
    await runCase({id:`discover-${anchor}`,account:source.account,prepare:source.prepare,source,learned,
      title:`独立探索 · ${topic}（来源 ${source.id}）`});
  }
}

async function runInteractive() {
  const cases = suite.cases.filter(testCase => testCase !== suite.startupCase);
  const branchMenu=()=>suite.parent?[]:derivedCases(baseSuite,learnedEntries).filter(c=>!cases.some(existing=>existing.id===c.id));
  const printBranches=()=>{
    for(const item of branchMenu())console.log(`  [${item.id}] ${item.title}（单独输入编码执行）`);
  };
  printSuiteMenu(cases);printBranches();
  if(leader)console.log('  r  恢复中断任务（跳过已结束用例）    new  人工核对写入后归档旧断点');
  const entry = suite.id === 'after-class-homework' && selections.find(item => item.id === 'case:hw-02-entry')?.cases[0];
  if (entry) console.log('  entry  仅验证专属探索入口，不播放视频');
  const terminal = createInterface({ input: process.stdin, output: process.stdout, crlfDelay: Infinity });
  const lines = terminal[Symbol.asyncIterator]();
  const handoff = await lendDevice(tools, () => {
    if (lease.busy()) throw Error('运行器正在执行恢复动作');
    if (!session || !app || !driver.alive()) throw new Error('请先在本轮菜单中运行一条用例以启动真机。');
    return deviceTools({session, caseRepo, folder:dirname(report), onTimeout:()=>{driverTimedOut=true;}});
  }).catch(error => console.warn(`本轮无法提供 MCP 接入，保留本地测试：${error.message}`));
  try {
    while (true) {
      handoff?.ready();
      process.stdout.write(`输入用例编码或序号（回车${proactiveAgent && leader?'由主 Agent 规划全部用例':'按顺序跑全部'}，0 结束并生成报告）：`);
      const { value, done } = await lines.next();
      if (done) return;
      if (handoff && !handoff.resume()) {
        console.log('Codex 正在控制设备，请先调用 end_test_session 归还控制权。');
        continue;
      }
      const choice = value.trim().toLowerCase();
      if (['0', '结束', 'q', 'quit'].includes(choice)) return;
      try {
        if(leader && ['r','new'].includes(choice)){
          if(choice==='new'){
            if(!app)app=await startDeviceApp();
            openMemory([], 'archive');
            console.log('旧断点已归档，请选择新任务');continue;
          }
          await runSuite([...cases,...branchMenu(),...(entry?[entry]:[])],true);
        } else if (entry && choice === 'entry') {
          await runSuite([entry]);
        } else if (choice === 'hw-01 replay' && cases.some(testCase => testCase.id === 'hw-01')) {
          await runCase(cases.find(testCase => testCase.id === 'hw-01'),process.env.IOS_CODEX_MODE==='script'?'script':'replay');
        } else if (!choice || choice === 'all') {
          await runSuite(cases);
        } else {
          const testCase = /^[1-9]\d*$/.test(choice) ? cases[Number(choice) - 1]
            : [...cases,...branchMenu()].find(testCase => testCase.id.toLowerCase() === choice);
          if (testCase) await runSuite([testCase]);
          else console.log('未找到该用例，请输入菜单中的编码或序号。');
        }
      }catch(error){
        if(error.code!=='TASK_CHOICE')throw error;
        console.log(`[任务断点] ${safe(error.message)}。输入 0 退出并保留断点。`);
        continue;
      }
      if (paymentHandoffUnresolved) return;
      await drainExploration();
    }
  } finally {
    terminal.close();
    await handoff?.close();
  }
}

function openMemory(cases,resume=false){
  if(!memoryScope)throw Error('无法确认账号和版本，不能恢复任务');
  try{
    const store=memory??taskMemory({tools,suite:baseSuite.id,account:digest(phone),build:[buildInfo.version,buildInfo.build],
      revision:digest([caseRepo,business.revision,process.env.IOS_AGENT_GOAL]),rules:business.memoryRules,log:progress.activity});
    if(resume==='archive'){store.archive();return;}
    const pending=store.start(cases,resume);
    memory=store;leader.bindMemory(memory);
    return pending;
  }catch(error){
    if(error.code==='TASK_CHOICE')throw error;
    throw Object.assign(error,{code:'TASK_MEMORY'});
  }
}
async function runSuite(cases=suite.cases,resume=false) {
  if(resume && !leader)throw Error('请在主 Agent 模式恢复任务');
  // Resolve the account/build scope before starting a case. A pending choice
  // must not generate a failed case, consume an attempt or invoke the model.
  if((resume || interactive && leader) && !app)app=await startDeviceApp();
  const remaining=leader && (memoryScope||resume)?openMemory(cases,resume):[...cases];
  taskCases=remaining;
  const interrupted=resume && memory.interrupted();
  if(resume)for(const item of memory.context().finished){
    const title=cases.find(c=>c.id===item.id)?.title??item.id;
    const result={caseId:item.id,title:`${title}（中断前 · ${item.status}）`,kind:'business',time:'0'};
    if(item.status==='失败'){result.failure='中断前已失败，请核对原执行记录';process.exitCode=1;}
    else if(item.status==='跳过')result.skipped='中断前已跳过';
    results.push(result);
  }
  while(remaining.length){
    const next=remaining.find(c=>c.id===interrupted)??(proactiveAgent && leader && remaining.length>1?await leader.select(remaining):remaining[0]);
    if(!next)throw Error('未选定有效用例');
    const passed=await runCase(next);
    remaining.splice(remaining.indexOf(next),1);
    if(!passed && (paymentHandoffUnresolved || !suite.continueOnFailure)){
      memory?.finish();
      for(const c of remaining)results.push({caseId:c.id,kind:'business',title:c.title,skipped:'前序用例未通过',time:'0'});
      return;
    }
  }
}

try {
  const selection=executionMode({mode:process.env.IOS_CODEX_MODE,provider:agentProvider,
    offline:process.env.IOS_TRACE_OFFLINE==='1',key:recoveryConfig.key,limit:scheduler.summary().limit});
  const sdkRecovery=selection==='recovery' && recoveryConfig.key && ['sdk','auto'].includes(agentProvider) && scheduler.summary().limit!==0;
  if(selection==='agent' || sdkRecovery){
    const task=process.env.IOS_BUSINESS_TASK?JSON.parse(await readFile(process.env.IOS_BUSINESS_TASK,'utf8')):{};
    business=await createBusiness({repo:caseRepo,tools,suite:baseSuite,task,offline:!!sdkRecovery,recognize:data=>localVision({tools,work,screenshot:async()=>data.toString('base64')})('ocr')});
    sharedAgent=continuousSession({...recoveryConfig,business,
      deviceToolsMode: process.env.IOS_AGENT_CASE === '1' || process.env.IOS_CODEX_MODE === 'agent-owned' ? 'tapwright' : 'legacy'});
    await sharedAgent.connect().catch(error=>console.warn(`主 Agent 会话待首次异常时重试：${safe(error.message)}`));
    for(const item of business.catalog())console.log(`[业务资料] ${item.kind} · ${item.revision??''} ${item.status??'已加载'} ${item.count??''}`);
  }
  if(selection==='agent'){
    leader=suiteAgent({suite:baseSuite,business,connect:sharedAgent.connect,proactive:proactiveAgent,exploration:process.env.IOS_AGENT_EXPLORE!=='0',goal:cleanEvidence(process.env.IOS_AGENT_GOAL||business.goal||baseSuite.title),config:recoveryConfig,scheduler,log:progress.activity});
    console.log(`${proactiveAgent?'主 Agent 规划整套任务':'脚本执行 · 受阻且证据不足时 SDK 直控设备'} · ${recoveryConfig.model} · 共享会话 · 预算 ${scheduler.summary().limit??'不限'}`);
  }else if(selection==='script')console.log('纯脚本执行，关闭模型和学习路径');
  else console.log(!recoveryConfig.key || agentProvider==='off' || scheduler.summary().limit===0?'本轮已关闭模型调用。':'本地脚本优先，异常时接管。');
  if (interactive) await runInteractive();
  else {await runSuite(suite.cases,process.env.IOS_AGENT_RESUME==='1');await drainExploration();}
} catch (error) {
  failure = describeFailure(error);
  console.error(failure);
  process.exitCode = 1;
} finally {
  await sharedAgent?.close().catch(()=>console.warn('持续 SDK 会话清理失败'));
  await leader?.close().catch(()=>console.warn('主 Agent 会话清理失败'));
  try {
    await stopDeviceApp();
  } catch (error) {
    const cleanupFailure = safe(`Stop the Appium session: ${error.message}`);
    console.error(cleanupFailure);
    failure ??= cleanupFailure;
    process.exitCode = 1;
  }
  await rm(work, { recursive: true, force: true });
  await mkdir(dirname(report), { recursive: true });
  const seconds = secondsSince(started);
  const orderedResults = failure ? [...results, { kind:'environment',title: '真机准备或清理', failure, time: seconds }] : results;
  const failures = orderedResults.filter(result => result.failure).length;
  const skipped = orderedResults.filter(result => result.skipped).length;
  const cases = orderedResults.map(result => {
    let outcome = '';
    if (result.failure) outcome = `<failure message="${xml(result.failure)}"/>`;
    if (result.skipped) outcome = `<skipped${result.optional?' type="optional"':''} message="${xml(result.skipped)}"/>`;
    const details = result.pages?.length || result.evidence || result.codex
      ? `<system-out>${xml(JSON.stringify({ pages: result.pages, evidence: result.evidence, codex: result.codex }))}</system-out>` : '';
    const kind=result.kind??'environment';
    const category=result.category??(result.failure?'environment':'');
    return `<testcase classname="GSLearnwhat.iOS" kind="${xml(kind)}" code="${xml(result.caseId??'')}" category="${xml(category)}" name="${xml(result.title)}" time="${result.time}">${outcome}${details}</testcase>`;
  });
  await writeFile(report, [
    '<?xml version="1.0" encoding="UTF-8"?>',
    `<testsuite name="${xml(suite.title)}" tests="${orderedResults.length}" failures="${failures}" errors="0" skipped="${skipped}" time="${seconds}">`,
    ...(buildInfo ? ['<properties>', ...Object.entries(buildInfo).map(([key, value]) =>
      `<property name="${key}" value="${xml(value)}"/>`), '</properties>'] : []),
    ...cases, '</testsuite>', '',
  ].join('\n'));
}
