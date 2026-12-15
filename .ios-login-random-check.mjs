import { execFile, spawn } from 'node:child_process';
import { randomInt } from 'node:crypto';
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

  stage = 'Install the IPA';
  console.log(`${stage} (${expected.CFBundleShortVersionString}, ${expected.CFBundleVersion})`);
  console.log('Verify the installed #261 build');

  stage = 'Verify the installed build';
  const apps = await mobile('listApps', { returnAttributes: ['CFBundleVersion'] });
  if (String(apps[bundleId]?.CFBundleVersion) !== String(expected.CFBundleVersion)) {
    throw new Error(`Expected build ${expected.CFBundleVersion}, found ${apps[bundleId]?.CFBundleVersion ?? 'no installation'}`);
  }

  stage = 'Launch app and read the native UI';
  await mobile('terminateApp', { bundleId });
  await mobile('launchApp', { bundleId }, 30_000);
  let foreground;
  for (let attempt = 0; attempt < 10; attempt++) {
    foreground = await mobile('activeAppInfo');
    if (foreground.bundleId === bundleId) break;
    await delay(500);
  }
  if (foreground?.bundleId !== bundleId) throw new Error(`Unexpected foreground app: ${foreground?.bundleId}`);
  const source = await request('GET', `/session/${session}/source`, null, 30_000);
  if (!source.includes('XCUIElementTypeApplication')) throw new Error('Native UI hierarchy is missing');
  const button = 'XCUIElementTypeButton';
  const page = () => request('GET', `/session/${session}/source`, null, 30_000);
  const hasLoginForm = tree => /(?:name|label)="(?:验证码登录|密码登录)"/.test(tree)
    && /(?:name|label|value)="(?:请输入手机号|请输入验证码|请输入密码|获取验证码)"/.test(tree);
  const hasOrders = tree => /(?:name|label)="我的订单"/.test(tree)
    && /(?:name|label)="已退费"/.test(tree);
  async function waitForPage(predicate, message) {
    for (let attempt = 0; attempt < 18; attempt++) {
      const tree = await page();
      if (predicate(tree)) return tree;
      await delay(500);
    }
    throw new Error(message);
  }
  async function find(label, type, optional = false) {
    const value = `visible == 1 AND ${type ? `type == "${type}" AND ` : ''}(label == "${label}" OR name == "${label}" OR value == "${label}")`;
    for (let attempt = 0; attempt < (optional ? 1 : 12); attempt++) {
      const locate = predicate => request('POST', `/session/${session}/elements`, { using: '-ios predicate string', value: predicate });
      let elements = await locate(value);
      if (elements.length > 1) elements = await locate(`hittable == 1 AND (${value})`);
      if (elements.length === 1) return elements[0]['element-6066-11e4-a52e-4f735466cecf'];
      if (elements.length > 1) throw new Error(`Expected one ${label} control, found ${elements.length}`);
      if (!optional) await delay(500);
    }
    if (!optional) throw new Error(`Missing ${label} control`);
  }
  const command = (id, action, data = {}) => request('POST', `/session/${session}/element/${id}/${action}`, data);
  const tap = async (label, type) => command(await find(label, type), 'click');
  async function fill(id, value) {
    await command(id, 'click');
    await command(id, 'clear');
    await command(id, 'value', { text: value });
  }
  const openMyTab = async () => {
    await tap('我的');
    await waitForPage(tree => /(?:name|label)="我的订单"/.test(tree), 'The My tab did not show 我的订单');
  };
  const tapOrders = async () => {
    console.log('点击「我的订单」右侧的「全部」');
    await tap('全部', button);
    return waitForPage(tree => hasOrders(tree) || hasLoginForm(tree), 'The order entry did not open the order list or login form');
  };

  stage = 'Open the order entry from the My tab';
  await tap('选课');
  await openMyTab();
  stage = 'Sign out the test account for a fresh login';
  const settings = await find('mine_home_set', button, true) ?? await find('设置', button, true);
  if (!settings) {
    const tree = await page();
    const width = Number(/<XCUIElementTypeApplication[^>]+\bwidth="(\d+)"/.exec(tree)?.[1]);
    const attr = (tag, key) => new RegExp(`(?:^| )${key}="([^"]*)"`).exec(tag)?.[1];
    const buttons = [...tree.matchAll(/<XCUIElementTypeButton\b[^>]*>/g)].filter(([tag]) => attr(tag, 'visible') === 'true')
      .map(([tag]) => Object.fromEntries(['x', 'y', 'width', 'height'].map(key => [key, Number(attr(tag, key))])))
      .filter(rect => rect.y < 180 && rect.x > 240 && rect.width <= 50);
    const settingsRect = buttons.find(rect => rect.width === 44 && rect.height === 44 && Math.abs(width - rect.x - rect.width - 6) <= 3);
    if (!settingsRect) {
      console.log(JSON.stringify({ width, buttons }));
      throw new Error('The settings control is not uniquely visible');
    }
    await mobile('tap', { x: settingsRect.x + 22, y: settingsRect.y + 22 });
  } else {
    await command(settings, 'click');
  }
  await tap('退出登录', button);
  await waitForPage(tree => tree.includes('确定退出登录吗'), 'The expected test-account sign-out prompt did not appear');
  await tap('确定', button);
  let destination = await waitForPage(hasLoginForm, 'The login form did not appear after sign-out');
  if (hasLoginForm(destination) && phone && password) {
    stage = 'Enter the test account in the password login form';
    console.log('进入登录页，使用测试账号进行密码登录');
    let passwordField = await find('请输入密码', 'XCUIElementTypeSecureTextField', true);
    if (!passwordField) {
      await tap('密码登录', button);
      passwordField = await find('请输入密码', 'XCUIElementTypeSecureTextField');
    }
    const phoneField = await find('请输入手机号', 'XCUIElementTypeTextField', true)
      ?? await find('请输入手机号');
    await fill(phoneField, phone);
    await fill(passwordField, password);
    await tap('登录', button);

    stage = 'Wait for password login to finish';
    let afterLogin = await waitForPage(tree => !hasLoginForm(tree) || /(?:name|label)="同意并打开"/.test(tree), 'Password login did not leave the login form');
    if (/(?:name|label)="同意并打开"/.test(afterLogin)) {
      await tap('同意并打开', button);
      afterLogin = await waitForPage(tree => !hasLoginForm(tree) && !/(?:name|label)="同意并打开"/.test(tree), 'Password login did not leave the login form');
    }
    if (/(?:name|label)="选择学员"/.test(afterLogin)) {
      stage = 'Select a random test student';
      if (await find('确认绑定', button, true)) throw new Error('The app requires an order binding before opening the order list');
      const labels = await request('POST', `/session/${session}/elements`, {
        using: 'xpath',
        value: '//XCUIElementTypeCell[.//XCUIElementTypeStaticText[@name="选择学员"]]//XCUIElementTypeStaticText[@visible="true" and not(@name="选择学员")]',
      });
      const cards = [];
      for (const label of labels) {
        const id = label['element-6066-11e4-a52e-4f735466cecf'];
        const rect = await request('GET', `/session/${session}/element/${id}/rect`);
        cards.push({ id, width: rect.width });
      }
      if (!cards.length) throw new Error('The student selection page has no visible student cards');
      // The student name spans the card. The code and grade each occupy half of it.
      const fullWidth = Math.max(...cards.map(card => card.width));
      const studentCards = cards.filter(card => card.width === fullWidth);
      const choice = randomInt(studentCards.length);
      console.log(`随机选择第 ${choice + 1} 张可见学员卡片，共 ${studentCards.length} 张`);
      await command(studentCards[choice].id, 'click');
      afterLogin = await waitForPage(tree => hasOrders(tree) || /(?:name|label)="我的"/.test(tree), 'Selecting the test student did not return to the app');
    }
    if (hasOrders(afterLogin)) {
      destination = afterLogin;
    } else {
      stage = 'Reopen the order entry after password login';
      await openMyTab();
      destination = await tapOrders();
    }
  }
  if (phone && !hasOrders(destination)) throw new Error('The order list did not open after password login');
  console.log(`Verified ${bundleId} build ${expected.CFBundleVersion}: 我的订单 → ${hasOrders(destination) ? '订单列表' : '登录页'}`);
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
