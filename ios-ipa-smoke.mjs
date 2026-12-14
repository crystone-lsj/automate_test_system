import { execFile, spawn } from 'node:child_process';
import { access, mkdir, mkdtemp, readFile, rm, stat, writeFile } from 'node:fs/promises';
import { tmpdir } from 'node:os';
import { dirname, join, resolve } from 'node:path';
import { createInterface } from 'node:readline';
import { setTimeout as delay } from 'node:timers/promises';
import { fileURLToPath, pathToFileURL } from 'node:url';
import { promisify } from 'node:util';
import { createPageTiming } from './ios-page-timing.mjs';

const exec = promisify(execFile);
const listMode = ['--list-suites', '--list-regressions'].includes(process.argv[2]) ? process.argv[2] : null;
const interactive = process.argv[3] === '--interactive';
const caseRepo = resolve(process.env.IOS_TEST_CASE_REPO || fileURLToPath(new URL('./学什么测试用例仓库/', import.meta.url)));

async function loadSelections() {
  const registry = join(caseRepo, 'suites.mjs');
  const { suites, startupCase } = await import(pathToFileURL(registry));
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
    return { id: `case:${id}`, title: `单条用例 · ${testCase.title}`, cases: [testCase] };
  });
  return [...suites, ...singleCases].map(suite => ({ ...suite, startupCase }));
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
const results = [];
const attempts = new Map();
const { IOS_TEST_PHONE: legacyPhone, IOS_TEST_PASSWORD: legacyPassword, ...appiumEnv } = process.env;
let phone;
let password;
const accountsFile = new URL('./.ios-test-accounts.local.json', import.meta.url);
const ipa = resolve(process.argv[2] ?? 'input/learnwhat.ipa');
const tools = fileURLToPath(new URL('.ios-smoke-tools/', import.meta.url));
const report = resolve(process.env.IOS_SMOKE_REPORT_PATH ?? 'reports/ios-smoke.xml');
const baseUrl = 'http://127.0.0.1:14723';
const bundleId = 'com.student.learnwhat';
const work = await mkdtemp(join(tmpdir(), 'gslearnwhat-smoke-'));
const started = Date.now();
let server;
let session;
let deviceId;
let appiumLog = '';
let failure;
let stage = 'Read IPA metadata';
const timing = createPageTiming();
let evidenceId = 0;
let currentContext;

const safe = value => [deviceId, phone, password, phone?.replace(/^(\d{3})(\d{4})(\d{4})$/, '$1 $2 $3')]
  .filter(Boolean).reduce((text, secret) => text.replaceAll(secret, '[redacted]'), String(value));
const xml = value => String(value).replace(/[\u0000-\u0008\u000b\u000c\u000e-\u001f]/g, '').replace(/[&<>"']/g, c => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&apos;' })[c]);

async function request(method, route, body, timeout = 15_000) {
  const response = await fetch(baseUrl + route, {
    method,
    headers: body ? { 'Content-Type': 'application/json' } : undefined,
    body: body ? JSON.stringify(body) : undefined,
    signal: AbortSignal.timeout(timeout),
  });
  const { value } = await response.json();
  if (!response.ok) {
    const error = new Error(value?.message ?? `HTTP ${response.status}`);
    error.webdriverError = value?.error;
    throw error;
  }
  return value;
}

function mobile(command, args = {}, timeout) {
  return request('POST', `/session/${session}/execute/sync`, { script: `mobile: ${command}`, args: [args] }, timeout);
}

function beginPage(title, options) {
  timing.begin(title, options);
  stage = title;
  console.log(`开始页面计时 ${title}`);
}

function setStage(name, expected) {
  stage = name;
  timing.stage(name, expected);
}

async function pageRequest(method, route, body, timeout = 15_000) {
  const maximum = timing.remaining(timeout);
  const start = performance.now();
  let label;
  if (route === '/context' && method === 'POST') label = '切换上下文';
  else if (route === '/contexts' || body?.script === 'mobile: getContexts') label = '查找 WebView';
  else if (['/source', '/execute/sync'].includes(route) && !body?.script?.startsWith('mobile:')) label = '读取页面';
  else if (route === '/elements' || route.endsWith('/displayed') || route.endsWith('/enabled')) label = '查询控件';
  try {
    const value = await request(method, `/session/${session}${route}`, body, maximum);
    if (route === '/context' && method === 'POST') currentContext = body.name;
    return value;
  } finally {
    if (label) timing.command(label, performance.now() - start);
  }
}

const cleanPageUrl = value => String(value ?? '').replace(/\?[^#]*/g, '').replace(/(#.*?)\?.*/, '$1');

function observePage({ title, url, state }) {
  timing.observe({ title: safe(title ?? ''), url: safe(cleanPageUrl(url)), state: state ? safe(state) : undefined });
}

async function failureEvidence() {
  const evidence = { screenshot: '', page: undefined };
  if (!session) return evidence;
  const prefix = `/session/${session}`;
  try {
    const data = await request('GET', `${prefix}/screenshot`, null, 6000);
    if (typeof data === 'string' && data.length) {
      const folder = join(dirname(report), 'evidence');
      await mkdir(folder, { recursive: true });
      const file = `failure-${++evidenceId}.png`;
      await writeFile(join(folder, file), Buffer.from(data, 'base64'));
      evidence.screenshot = `evidence/${file}`;
    }
  } catch (error) {
    evidence.screenshotError = safe(error.message);
  }
  try {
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

const pageTimings = () => timing.snapshot().map(page => ({ ...page, title: safe(page.title), expected: safe(page.expected),
  steps: page.steps.map(step => ({ ...step, label: safe(step.label) })) }));

function pageMobile(command, args = {}, timeout) {
  return pageRequest('POST', '/execute/sync', { script: `mobile: ${command}`, args: [args] }, timeout);
}

async function launchNativeApp({ allowStartupAlert = false } = {}) {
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
  stage = '检查 WebDriverAgent 签名配置';
  const { IOS_SMOKE_XCODE_TEAM_ID: xcodeTeamId, IOS_SMOKE_WDA_BUNDLE_ID: wdaBundleId } = process.env;
  if (!xcodeTeamId || !wdaBundleId) {
    throw new Error('请先运行「安装学什么测试环境.command」，填写 Apple Team ID 和 WDA Bundle ID。');
  }
  stage = '读取用例仓库的页面操作';
  const { createApp } = await import(pathToFileURL(join(caseRepo, 'app.mjs')));
  if (typeof createApp !== 'function') throw new Error('app.mjs 需要导出 createApp。');
  stage = '读取用例的测试账号';
  const businessCases = suite.cases.filter(testCase => testCase !== suite.startupCase);
  const account = await readSuiteAccount(businessCases.length ? businessCases : suite.cases);
  ({ phone, password } = account ?? (suite.startupCase && await readSuiteAccount([suite.startupCase])) ?? {});
  stage = 'Read IPA metadata';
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
  const expected = JSON.parse(metadata);
  if (expected.CFBundleIdentifier !== bundleId || !expected.CFBundleVersion || !expected.CFBundleShortVersionString) {
    throw new Error('IPA is not a valid GSLearnwhat build');
  }

  stage = '识别 USB 真机';
  const inventory = join(work, 'devices.json');
  await exec('/usr/bin/xcrun', ['devicectl', 'list', 'devices', '--json-output', inventory], { timeout: 15_000 });
  const { result } = JSON.parse(await readFile(inventory, 'utf8'));
  const devices = result.devices.filter(device =>
    ['iPhone', 'iPad'].includes(device.hardwareProperties?.deviceType)
    && device.connectionProperties?.transportType === 'wired'
  );
  if (devices.length === 0) throw new Error('未识别到 USB 连接的 iPhone 或 iPad。请解锁设备并确认已信任这台 Mac。');
  if (devices.length > 1) throw new Error(`检测到 ${devices.length} 台 USB 真机。请只保留本次要测试的一台设备。`);
  const [device] = devices;
  deviceId = device.hardwareProperties.udid;
  if (!deviceId) throw new Error('无法读取真机标识，请检查设备是否已与 Mac 配对。');
  console.log(`测试设备 ${device.hardwareProperties.deviceType} · ${device.deviceProperties?.osVersionNumber ?? '系统版本未知'}`);

  stage = 'Start Appium';
  server = spawn(join(tools, 'node_modules/.bin/appium'), ['--address', '127.0.0.1', '--port', '14723', '--log-no-colors'], {
    env: { ...appiumEnv, APPIUM_HOME: join(tools, 'drivers') },
    stdio: ['ignore', 'pipe', 'pipe'],
  });
  server.on('error', error => { appiumLog += `${error.message}\n`; });
  for (const stream of [server.stdout, server.stderr]) stream.on('data', chunk => { appiumLog = (appiumLog + chunk).slice(-32_000); });
  for (let attempt = 0; ; attempt++) {
    try {
      if ((await request('GET', '/status', null, 750)).ready) break;
    } catch (error) {
      if (attempt >= 29 || server.exitCode !== null) throw error;
    }
    await delay(250);
  }

  stage = 'Start WebDriverAgent';
  console.log(stage);
  const capabilities = {
    platformName: 'iOS',
    'appium:automationName': 'XCUITest',
    'appium:udid': deviceId,
    'appium:noReset': true,
    // Installation is handled after session creation. Use the app ID for Web Inspector discovery.
    'appium:additionalWebviewBundleIds': [bundleId],
    ...((suite.id === 'after-class-homework' || suite.id.startsWith('case:hw-')) ? {
      'appium:webviewConnectRetries': 2,
      'appium:webviewConnectTimeout': 5000,
      'appium:waitForIdleTimeout': 2,
      pageLoadStrategy: 'eager',
    } : {}),
    // Own the WDA process for this run so deleting the session stops XCTest.
    'appium:useNewWDA': true,
    'appium:xcodeOrgId': xcodeTeamId,
    'appium:xcodeSigningId': process.env.IOS_SMOKE_XCODE_SIGNING_ID || 'Apple Development',
    'appium:updatedWDABundleId': wdaBundleId,
    'appium:derivedDataPath': join(tools, 'DerivedData'),
    'appium:showXcodeLog': true,
    'appium:wdaLaunchTimeout': 60_000,
    'appium:newCommandTimeout': interactive ? 0 : 240,
  };
  const wdaStarted = Date.now();
  ({ sessionId: session } = await request('POST', '/session', { capabilities: { alwaysMatch: capabilities } }, 120_000));
  console.log(`WebDriverAgent 已就绪（${((Date.now() - wdaStarted) / 1000).toFixed(1)} 秒）`);

  stage = '核对真机已安装版本';
  const versionKeys = ['CFBundleShortVersionString', 'CFBundleVersion'];
  const getInstalled = async () => (await mobile('listApps', { returnAttributes: versionKeys }))[bundleId];
  const matchesIPA = installed => versionKeys.every(key => String(installed?.[key] ?? '') === String(expected[key] ?? ''));
  let installed = await getInstalled();
  const version = `${expected.CFBundleShortVersionString}, ${expected.CFBundleVersion}`;
  if (matchesIPA(installed) && process.env.IOS_SMOKE_FORCE_INSTALL !== '1') {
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

  let screenReader;
  const app = createApp({
    request: pageRequest,
    mobile: pageMobile,
    phone, password, beginPage, setStage, observePage,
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
  return app;
}

let app;
const secondsSince = time => ((Date.now() - time) / 1000).toFixed(3);

function describeFailure(error) {
  const message = safe(`${stage}: ${error.message}`);
  if (stage !== 'Start WebDriverAgent') return message;
  const xcodeErrors = appiumLog.split('\n').filter(line => line.includes('[Xcode]')
    && /error:|unable to find|ineligible|timed out|locked/i.test(line)).slice(-6);
  const detail = safe(xcodeErrors.map(line => line.replace(/^.*?\[Xcode\]\s*/, '').trim()).join(' · '));
  return detail ? `${message} · Xcode 诊断：${detail}` : message;
}

async function stopDeviceApp() {
  app = undefined;
  try {
    if (session) await request('DELETE', `/session/${session}`, null, 30_000);
  } finally {
    session = undefined;
    currentContext = undefined;
    if (server) {
      server.kill();
      server.stdout.destroy();
      server.stderr.destroy();
      server = undefined;
    }
  }
}

async function runCase(testCase) {
  timing.clear();
  const attempt = (attempts.get(testCase.id) ?? 0) + 1;
  attempts.set(testCase.id, attempt);
  const title = attempt === 1 ? testCase.title : `${testCase.title}（第 ${attempt} 次）`;
  const startup = suite.startupCase;
  const startupOnly = testCase === startup;
  const prepareStarted = Date.now();
  let input;
  try {
    input = await testCase.prepare?.();
  } catch (error) {
    const skipped = safe(`测试数据未就绪：${error.message}`);
    console.error(`跳过 ${title} · ${skipped}`);
    results.push({ title, skipped, time: secondsSince(prepareStarted) });
    process.exitCode = 1;
    return false;
  }

  const startupStarted = Date.now();
  const startupTitle = startupOnly ? title : `前置 · ${title} · ${startup?.title ?? 'iOS 启动与登录'}`;
  try {
    if (!app) app = await startDeviceApp();
    beginPage('启动 App 并准备登录', { timeout: 90_000, expected: '首页或登录页' });
    console.log(`运行 ${startupTitle}`);
    await pageRequest('POST', '/context', { name: 'NATIVE_APP' }, 30_000);
    const initialTree = await launchNativeApp({ allowStartupAlert: true });
    if (startup) await startup.run(app, { initialTree });
    else await app.prepareForBusinessTests({ initialTree });
    results.push({ title: startupTitle, time: secondsSince(startupStarted), pages: pageTimings() });
    console.log(`用例通过 ${startupTitle}`);
  } catch (error) {
    const failure = describeFailure(error);
    console.error(failure);
    const time = secondsSince(startupStarted);
    const pages = pageTimings();
    results.push({ title: startupTitle, failure, time, pages, evidence: await failureEvidence() });
    if (!startupOnly) {
      console.error(`跳过 ${title} · 启动与登录检查失败`);
      results.push({ title, skipped: '启动与登录检查失败', time: '0' });
    }
    process.exitCode = 1;
    if (!app || error.webdriverError === 'invalid session id' || server?.exitCode != null) {
      await stopDeviceApp().catch(error => console.error(safe(`清理设备会话失败：${error.message}`)));
    }
    return false;
  }
  if (startupOnly) return true;

  const caseStarted = Date.now();
  setStage(testCase.title);
  const businessPageIndex = Math.max(0, pageTimings().length - 1);
  console.log(`运行用例 ${title}`);
  try {
    await testCase.run(app, input);
    results.push({ title, time: secondsSince(caseStarted), pages: pageTimings().slice(businessPageIndex) });
    console.log(`用例通过 ${title}`);
    return true;
  } catch (error) {
    const message = describeFailure(error);
    const skipped = error.code === 'IOS_TEST_BLOCKED';
    console.error(skipped ? `跳过 ${title} · ${message}` : message);
    const time = secondsSince(caseStarted);
    const pages = pageTimings().slice(businessPageIndex);
    results.push({ title, [skipped ? 'skipped' : 'failure']: message, time, pages, evidence: await failureEvidence() });
    process.exitCode = 1;
    if (error.webdriverError === 'invalid session id' || server?.exitCode != null) {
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
}

async function runInteractive() {
  const cases = suite.cases.filter(testCase => testCase !== suite.startupCase);
  printSuiteMenu(cases);
  const terminal = createInterface({ input: process.stdin, output: process.stdout, crlfDelay: Infinity });
  const lines = terminal[Symbol.asyncIterator]();
  try {
    while (true) {
      process.stdout.write('输入用例编码或序号（回车按顺序跑全部，0 结束并生成报告）：');
      const { value, done } = await lines.next();
      if (done) return;
      const choice = value.trim().toLowerCase();
      if (['0', '结束', 'q', 'quit'].includes(choice)) return;
      if (!choice || choice === 'all') {
        for (const testCase of cases) await runCase(testCase);
      } else {
        const testCase = /^[1-9]\d*$/.test(choice) ? cases[Number(choice) - 1]
          : cases.find(testCase => testCase.id.toLowerCase() === choice);
        if (testCase) await runCase(testCase);
        else console.log('未找到该用例，请输入菜单中的编码或序号。');
      }
    }
  } finally {
    terminal.close();
  }
}

async function runSuite() {
  for (const [index, testCase] of suite.cases.entries()) {
    const passed = await runCase(testCase);
    if (!passed && !suite.continueOnFailure) {
      for (const remaining of suite.cases.slice(index + 1)) {
        results.push({ title: remaining.title, skipped: '前序用例未通过', time: '0' });
      }
      return;
    }
  }
}

try {
  if (interactive) await runInteractive();
  else await runSuite();
} catch (error) {
  failure = describeFailure(error);
  console.error(failure);
  process.exitCode = 1;
} finally {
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
  const orderedResults = failure ? [...results, { title: '真机准备或清理', failure, time: seconds }] : results;
  const failures = orderedResults.filter(result => result.failure).length;
  const skipped = orderedResults.filter(result => result.skipped).length;
  const cases = orderedResults.map(result => {
    let outcome = '';
    if (result.failure) outcome = `<failure message="${xml(result.failure)}"/>`;
    if (result.skipped) outcome = `<skipped message="${xml(result.skipped)}"/>`;
    const details = result.pages?.length || result.evidence
      ? `<system-out>${xml(JSON.stringify({ pages: result.pages, evidence: result.evidence }))}</system-out>` : '';
    return `<testcase classname="GSLearnwhat.iOS" name="${xml(result.title)}" time="${result.time}">${outcome}${details}</testcase>`;
  });
  await writeFile(report, [
    '<?xml version="1.0" encoding="UTF-8"?>',
    `<testsuite name="${xml(suite.title)}" tests="${orderedResults.length}" failures="${failures}" errors="0" skipped="${skipped}" time="${seconds}">`,
    ...cases, '</testsuite>', '',
  ].join('\n'));
}
