import { configurePermissions } from './adapters/ios-permissions.mjs';
import { execFile, spawn } from 'node:child_process';
import { promisify } from 'node:util';
import { fileURLToPath } from 'node:url';
import { createRequire } from 'node:module';
import { join, dirname } from 'node:path';
import { setTimeout as delay } from 'node:timers/promises';
import { createConnection } from 'node:net';

export const bundleId = 'com.student.learnwhat';
export const wdaPort = 8100;
const baseUrl = 'http://127.0.0.1:14723';
const exec = promisify(execFile);

export async function wiredDevices() {
  const { stdout } = await exec('/usr/bin/xcrun', ['devicectl', 'list', 'devices', '--json-output', '-', '--quiet'], { timeout: 15_000 });
  const { result } = JSON.parse(stdout);
  return result.devices.filter(device =>
    ['iPhone', 'iPad'].includes(device.hardwareProperties?.deviceType)
    && device.connectionProperties?.transportType === 'wired'
  );
}

export async function request(method, route, body, timeout = 15_000) {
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

async function occupied(port) {
  return new Promise(resolve => {
    const socket = createConnection({ host: '127.0.0.1', port });
    const done = busy => { socket.destroy(); resolve(busy); };
    socket.once('connect', () => done(true));
    socket.once('error', () => done(false));
    socket.setTimeout(800, () => done(true));
  });
}

// Terminal commands can inherit a different nvm default from the Finder launcher.
// Resolve the engine against the installed Appium package before starting its local server.
export async function appiumRuntime(tools, env = process.env) {
  const entry = join(tools, 'node_modules/.bin/appium');
  const load = createRequire(entry);
  let engine, satisfies;
  try {
    engine = load('../appium/package.json').engines.node;
    satisfies = load('semver').satisfies;
  } catch (cause) {
    throw new Error('本地 Appium 安装不完整，请运行「安装学什么测试环境.command」。', { cause });
  }
  if (!env.IOS_SMOKE_NODE && satisfies(process.version, engine)) return { binary: process.execPath, version: process.version, entry };
  const helper = fileURLToPath(new URL('./本地环境.zsh', import.meta.url));
  const {stdout} = await exec('/bin/zsh', ['-f', '-c',
    `source "$1" && choose_test_node && "$node_bin" -p 'JSON.stringify({binary:process.execPath,version:process.version})'`,
    'appium-runtime',helper], { env, timeout: 10000 }).catch(cause => {
    throw new Error(`Appium 不支持当前 Node ${process.version} 或指定的 IOS_SMOKE_NODE。请安装 Node 24.15 以上的 24.x 或检查 IOS_SMOKE_NODE。`, {cause});
  });
  const selected = JSON.parse(stdout);
  if (!satisfies(selected.version,engine)) throw Error(`Appium 需要 Node ${engine}，检测到 ${selected.version}`);
  return {...selected,entry};
}

export function createDriver(tools, log = console.log) {
  let server, session, appiumLog = '';
  async function start({ deviceId, interactive = true, hybrid = true, onStage = () => {} }) {
    if (server || await occupied(14723) || await occupied(wdaPort)) throw new Error('Appium 或 WDA 端口正忙，请先结束旧会话或连接现有运行器。');
    onStage('检查 Appium 运行环境');
    const { binary, version, entry } = await appiumRuntime(tools);
    if (binary !== process.execPath) log(`终端 Node ${process.version}，Appium 自动使用 Node ${version}`);
    const appiumEnv = { PATH: `${dirname(binary)}:${process.env.PATH}`, HOME: process.env.HOME };
    for (const key of ['USER', 'TMPDIR', 'LANG', 'DEVELOPER_DIR', 'SHELL', 'LOGNAME', 'LC_ALL', 'SSH_AUTH_SOCK']) {
      if (process.env[key]) appiumEnv[key] = process.env[key];
    }
    appiumLog = '';
    onStage('Start Appium');
    server = spawn(binary, [entry, '--address', '127.0.0.1', '--port', '14723', '--log-no-colors'], {
      env: { ...appiumEnv, APPIUM_HOME: join(tools, 'drivers') },
      stdio: ['ignore', 'pipe', 'pipe'],
    });
    server.on('error', error => { appiumLog += `${error.message}\n`; });
    for (const stream of [server.stdout, server.stderr]) stream.on('data', chunk => { appiumLog = (appiumLog + chunk).slice(-32_000); });
    for (let attempt = 0; ; attempt++) {
      try {
        if ((await request('GET', '/status', null, 750)).ready) break;
      } catch (error) {
        if (attempt >= 29 || server.exitCode !== null || !server.pid) {
          const reason = appiumLog.match(/Node version must be at least [^\r\n]+|EADDRINUSE|MODULE_NOT_FOUND|EACCES|EPERM/)?.[0]
            ?? error.cause?.code ?? error.name;
          throw new Error(`Appium 启动失败（127.0.0.1:14723，Node ${version}，${reason}）`, { cause:error });
        }
      }
      if (attempt >= 29) throw new Error('Appium 未能就绪');
      await delay(250);
    }

    onStage('Start WebDriverAgent');
    const capabilities = {
      platformName: 'iOS',
      'appium:automationName': 'XCUITest',
      'appium:udid': deviceId,
      'appium:noReset': true,
      // Installation is handled after session creation. Use the app ID for Web Inspector discovery.
      'appium:additionalWebviewBundleIds': [bundleId],
      ...(hybrid ? {
        'appium:webviewConnectRetries': 2,
        'appium:webviewConnectTimeout': 5000,
        'appium:waitForIdleTimeout': 0.5,
        pageLoadStrategy: 'eager',
      } : {}),
      // Own the WDA process for this run so deleting the session stops XCTest.
      'appium:useNewWDA': true,
      'appium:wdaLocalPort': wdaPort,
      'appium:xcodeOrgId': process.env.IOS_SMOKE_XCODE_TEAM_ID || '3W9KTLBDU2',
      'appium:xcodeSigningId': process.env.IOS_SMOKE_XCODE_SIGNING_ID || 'Apple Development',
      'appium:updatedWDABundleId': process.env.IOS_SMOKE_WDA_BUNDLE_ID || 'com.student.learnwhat.wda',
      'appium:derivedDataPath': join(tools, 'DerivedData'),
      'appium:showXcodeLog': true,
      'appium:wdaLaunchTimeout': 60_000,
      'appium:newCommandTimeout': interactive ? 0 : 240,
    };
    const wdaStarted = Date.now();
    ({ sessionId: session } = await request('POST', '/session', { capabilities: { alwaysMatch: capabilities } }, 120_000));
    log(`WebDriverAgent 已就绪（${((Date.now() - wdaStarted) / 1000).toFixed(1)} 秒）`);
    const monitoring = await configurePermissions(session, request).catch(() => false);
    log(monitoring ? '已启用 iOS 权限弹窗自动允许' : '当前驱动未启用权限监听，保留用例内的权限检查');
    return session;
  }
  async function stop(driverTimedOut = false) {
    try {
      if (session) await request('DELETE', `/session/${session}`, null, driverTimedOut ? 2500 : 30_000);
    } finally {
      session = undefined;
      const child = server;
      server = undefined;
      if (child && child.pid && child.exitCode === null && child.signalCode === null) {
        const closed = new Promise(resolve => child.once('exit', resolve));
        child.kill();
        const timer = setTimeout(() => child.kill('SIGKILL'), 3500);
        try { await closed; } finally { clearTimeout(timer); }
      }
      child?.stdout.destroy();
      child?.stderr.destroy();
    }
  }
  return { start, stop, log: () => appiumLog, alive: () => Boolean(server?.pid && server.exitCode == null && server.signalCode == null) };
}
