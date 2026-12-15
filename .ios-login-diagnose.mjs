import { execFile, spawn } from 'node:child_process';
import { access, mkdir, mkdtemp, readFile, rm, writeFile } from 'node:fs/promises';
import { tmpdir } from 'node:os';
import { dirname, join, resolve } from 'node:path';
import { setTimeout as delay } from 'node:timers/promises';
import { fileURLToPath } from 'node:url';
import { promisify } from 'node:util';

const exec = promisify(execFile);
const { IOS_TEST_PHONE: phone, IOS_TEST_PASSWORD: password, ...appiumEnv } = process.env;
const ipa = resolve(process.argv[2] ?? 'input/learnwhat.ipa');
const tools = fileURLToPath(new URL('.ios-smoke-tools/', import.meta.url));
const report = resolve('reports/ios-smoke.xml');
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
  if (!response.ok) throw new Error(value?.message ?? `HTTP ${response.status}`);
  return value;
}

function mobile(command, args = {}, timeout) {
  return request('POST', `/session/${session}/execute/sync`, { script: `mobile: ${command}`, args: [args] }, timeout);
}

try {
  if (Boolean(phone) !== Boolean(password)) throw new Error('Set both iOS test account variables');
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
  if (expected.CFBundleIdentifier !== bundleId || !expected.CFBundleVersion) throw new Error('IPA is not a valid GSLearnwhat build');

  stage = 'Find the USB iPhone';
  const inventory = join(work, 'devices.json');
  await exec('/usr/bin/xcrun', ['devicectl', 'list', 'devices', '--json-output', inventory], { timeout: 15_000 });
  const { result } = JSON.parse(await readFile(inventory, 'utf8'));
  const phones = result.devices.filter(device => device.hardwareProperties?.deviceType === 'iPhone' && device.connectionProperties?.transportType === 'wired');
  if (phones.length !== 1) throw new Error(`Expected exactly one USB iPhone, found ${phones.length}`);
  deviceId = phones[0].hardwareProperties.udid;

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
    // Own the WDA process for this run so deleting the session stops XCTest.
    'appium:useNewWDA': true,
    'appium:xcodeOrgId': '3W9KTLBDU2',
    'appium:xcodeSigningId': 'Apple Development',
    'appium:updatedWDABundleId': 'com.student.learnwhat.wda',
    'appium:derivedDataPath': join(tools, 'DerivedData'),
    'appium:showXcodeLog': true,
    'appium:wdaLaunchTimeout': 60_000,
    'appium:newCommandTimeout': 240,
  };
  ({ sessionId: session } = await request('POST', '/session', { capabilities: { alwaysMatch: capabilities } }, 120_000));

  const tree = await request('GET', `/session/${session}/source`, null, 30_000);
  const safeLabels = /选择学员|选择学生|请选择|完善信息|完善资料|重置密码|修改密码|密码过于简单|去修改|暂不修改|稍后|暂不|跳过|以后再说|确认|选课|学习|我的订单|我的|支付|验证码登录|密码登录|学校|补充信息|绑定手机号/g;
  console.log(JSON.stringify({foreground:(await mobile('activeAppInfo')).bundleId,markers:[...new Set(tree.match(safeLabels)??[])],cells:(tree.match(/<XCUIElementTypeCell\b/g)??[]).length,tables:(tree.match(/<XCUIElementTypeTable\b/g)??[]).length}));

  const cards = [...tree.matchAll(/<XCUIElementType(?:Image|StaticText|Button)\b[^>]*>/g)];
  const attrs = (tag, key) => new RegExp(`(?:^| )${key}="([^"]*)"`).exec(tag)?.[1] ?? '';
  console.log(JSON.stringify(cards.filter(([tag])=>attrs(tag,'visible')!=='false').map(([tag])=>({type:tag.match(/XCUIElementType(\w+)/)[1],name:/^(?:选择学员|确认绑定|student_unselected|student_selected|年级待完善)$/.test(attrs(tag,'name')) ? attrs(tag,'name') : '[hidden]',x:attrs(tag,'x'),y:attrs(tag,'y'),height:attrs(tag,'height')}))));
} catch (error) {
  failure = safe(`${stage}: ${error.message}`);
  console.error(failure);
  const diagnostics = appiumLog.split('\n').filter(line => /error|failed|timeout|locked/i.test(line)).slice(-12);
  if (!password && diagnostics.length) console.error(safe(diagnostics.join('\n')));
  process.exitCode = 1;
} finally {
  if (session) {
    try {
      await request('DELETE', `/session/${session}`, null, 30_000);
    } catch (error) {
      const cleanupFailure = safe(`Stop the Appium session: ${error.message}`);
      console.error(cleanupFailure);
      failure ??= cleanupFailure;
      process.exitCode = 1;
    }
  }
  if (server) {
    server.kill();
    server.stdout.destroy();
    server.stderr.destroy();
  }
  await rm(work, { recursive: true, force: true });
  await mkdir(dirname(report), { recursive: true });
  const seconds = ((Date.now() - started) / 1000).toFixed(3);
  await writeFile(report, `<?xml version="1.0" encoding="UTF-8"?>\n<testsuite name="GSLearnwhat iOS smoke" tests="1" failures="${failure ? 1 : 0}" errors="0" time="${seconds}"><testcase classname="GSLearnwhat.iOS" name="installLaunchAndOpenOrderEntry" time="${seconds}">${failure ? `<failure message="${xml(failure)}"/>` : ''}</testcase></testsuite>\n`);
}
