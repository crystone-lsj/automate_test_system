import { promisify } from 'node:util';
import { execFile } from 'node:child_process';
import { randomUUID } from 'node:crypto';
import { createServer } from 'node:http';
import { mkdir, readFile, rename, writeFile } from 'node:fs/promises';
import { join } from 'node:path';
import { fileURLToPath } from 'node:url';

const exec = promisify(execFile);
const sdkLocation = new URL('./.ios-smoke-tools/codex/node_modules/@openai/codex-sdk/dist/index.js', import.meta.url);
const serverSource = fileURLToPath(new URL('./ios-codex-mcp.mjs', import.meta.url));
const caseId = 'hw-01';
const searchActions = new Set(['wait-learning', 'scroll-top', 'scroll-down', 'expand-lesson', 'enter-course', 'use-fallback-course']);
const requiredSteps = ['check-startup', 'open-learning', 'enter-exercise', 'open-camera', 'take-one-photo',
  'open-confirmation', 'submit-once', 'check-return', 'check-submitted', 'check-grading'];
const maxActions = 100;
const blocked = message => Object.assign(new Error(message), { code: 'IOS_CODEX_BLOCKED' });

export async function loadCodex() {
  const binary = process.env.IOS_CODEX_BIN || 'codex';
  const { Codex } = await import(sdkLocation).catch(() => {
    throw blocked('请先运行「安装学什么测试环境.command」，安装 Codex SDK。');
  });
  try {
    await exec(binary, ['login', 'status'], { timeout: 8000 });
  } catch (error) {
    if (error.code === 'ENOENT') throw blocked('找不到 Codex CLI，请安装并在终端运行 codex login。');
    if (/not logged in/i.test(`${error.stdout ?? ''}\n${error.stderr ?? ''}`)) throw blocked('Codex CLI 未登录。请在终端运行 codex login 后再执行。');
    throw blocked('无法确认 Codex CLI 登录状态，请在终端运行 codex login status。');
  }
  return Codex;
}

const scriptFolder = (repo, kind) => join(repo, 'regressions', kind);
const scriptName = `${caseId}.json`;
function validSteps(steps) {
  const required = steps.filter(step => !searchActions.has(step));
  if (JSON.stringify(required) !== JSON.stringify(requiredSteps)) return false;
  const start = steps.indexOf('open-learning');
  const end = steps.indexOf('enter-exercise');
  return steps.every((step, index) => !searchActions.has(step) || (index > start && index < end));
}

async function readScript(repo, kind, optional = false) {
  try {
    const path = join(scriptFolder(repo, kind), scriptName);
    const document = JSON.parse(await readFile(path, 'utf8'));
    if (document.version !== 1 || document.caseId !== caseId || !Array.isArray(document.steps) ||
      !document.steps.length || document.steps.length > maxActions ||
      !validSteps(document.steps)) {
      throw blocked(`${kind}/${scriptName} 格式无效。`);
    }
    return document;
  } catch (error) {
    if (error.code !== 'ENOENT') throw error;
    if (optional) return null;
    throw blocked('还没有 HW-01 候选脚本。先用 Codex 跑通一次，再选择验证脚本。');
  }
}

export async function createPilot({ mode, caseRepo, work, reportDir, attempt, redact, Codex }) {
  const replay = mode === 'replay';
  const reference = await readScript(caseRepo, replay ? 'candidates' : 'published', !replay);
  const events = [];
  let pending = null;
  let current;
  let revision = 0;
  let busy = false;
  let failure;
  let connected = false;
  let outstanding;
  let finalization;
  let agentTimeMs = 0;
  let deviceTimeMs = 0;
  let cursor = 0;
  const steps = [];
  const replaySteps = reference?.steps.filter(step => !searchActions.has(step));
  const token = randomUUID();
  // macOS limits Unix socket paths to 103 bytes. /tmp also avoids long workspace paths.
  const socketPath = `/tmp/ios-test-${token}.sock`;

  async function tools(name, args) {
    if (busy || !current) return { error: '当前没有可操作步骤。' };
    if (failure) return { error: '步骤已失败，请结束本轮。' };
    busy = true;
    const started = performance.now();
    try {
      if (name === 'observe') {
        pending = null;
        const state = await current.observe();
        pending = state.done ? null : { revision: ++revision, state };
        const actions = (state.actions ?? []).map(({ id, label }) => ({ id, label: redact(label) }));
        const observation = { page: redact(state.page), status: redact(state.status), actions };
        events.push({ kind: 'observation', ...observation });
        return { ...observation, done: Boolean(state.done), revision };
      }
      if (name !== 'act' || !pending || args.revision !== pending.revision) return { error: '页面观察已失效，请重新 observe。' };
      const action = pending.state.actions.find(option => option.id === args.action);
      if (!action) return { error: '动作不在当前页面允许的列表中，请重新 observe。' };
      pending = null;
      if (steps.length >= maxActions) throw blocked('已达到单条用例允许的最大动作数。');
      const entry = { kind: 'action', id: action.id, label: redact(action.label), status: 'started' };
      events.push(entry);
      const actionStarted = performance.now();
      try {
        await action.run();
        entry.status = 'passed';
        steps.push(action.id);
      } catch (error) {
        entry.status = 'failed';
        throw error;
      } finally {
        entry.elapsedMs = Math.round(performance.now() - actionStarted);
      }
      return { executed: action.id };
    } catch (error) {
      failure = error;
      events.push({ kind: 'error', message: redact(error.message), code: error.code ?? null });
      return { error: '动作或断言失败。运行器已记录证据，请结束本轮。' };
    } finally {
      deviceTimeMs += performance.now() - started;
      busy = false;
    }
  }

  const server = createServer(async (request, response) => {
    if (request.method !== 'POST' || request.url !== '/tool' || request.headers.authorization !== `Bearer ${token}`) {
      response.writeHead(403).end();
      return;
    }
    try {
      let body = '';
      for await (const chunk of request) {
        body += chunk;
        if (body.length > 4096) return void response.writeHead(413).end();
      }
      const { name, args } = JSON.parse(body);
      const call = tools(name, args ?? {});
      if (!outstanding) outstanding = call;
      const result = await call;
      if (outstanding === call) outstanding = undefined;
      response.writeHead(200, { 'content-type': 'application/json' }).end(JSON.stringify(result));
    } catch {
      response.writeHead(400).end('{}');
    }
  });
  let thread;
  if (!replay) {
    await new Promise((resolve, reject) => {
      server.once('error', reject);
      server.listen(socketPath, () => { connected = true; resolve(); });
    });
    const env = Object.fromEntries(Object.entries(process.env).filter(([key]) =>
      /^(?:PATH|HOME|USER|LOGNAME|TMPDIR|SHELL|LANG|LC_[A-Z_]+|CODEX_HOME|HTTPS?_PROXY|ALL_PROXY|NO_PROXY)$/i.test(key)));
    const codex = new Codex({
      env,
      codexPathOverride: process.env.IOS_CODEX_BIN || 'codex',
      config: { features: { shell_tool: false, unified_exec: false, skill_search: false },
        mcp_servers: { ios_test: { command: process.execPath, args: [serverSource, socketPath, token], startup_timeout_sec: 15, tool_timeout_sec: 220, required: true } } },
    });
    thread = codex.startThread({ workingDirectory: work, skipGitRepoCheck: true, approvalPolicy: 'never',
      sandboxMode: 'read-only', webSearchMode: 'disabled', networkAccessEnabled: false });
  }

  async function run(phase, controller, objective) {
    current = controller;
    const started = performance.now();
    const previousDeviceMs = deviceTimeMs;
    try {
      if (replay) {
        while (true) {
          const observation = await tools('observe', {});
          if (failure) throw failure;
          if (observation.done) break;
          const expected = replaySteps[cursor];
          const available = observation.actions.map(action => action.id);
          const next = available.includes(expected) ? expected : available.find(action => searchActions.has(action));
          if (!next || (next !== expected && expected !== 'enter-exercise')) {
            throw blocked(`候选脚本第 ${cursor + 1} 步（${expected ?? '没有后续动作'}）与当前页面不匹配。`);
          }
          await tools('act', { revision: observation.revision, action: next });
          if (failure) throw failure;
          if (next === expected) cursor++;
        }
        if (phase === 'business' && cursor !== replaySteps.length) throw blocked('断言执行完成，但候选脚本仍有未回放的步骤。');
      } else {
        const intent = [
          `运行 HW-01 的${phase === 'startup' ? '启动与登录' : '巩固练习拍照提交'}阶段。`, objective,
          '只调用 ios_test 的 observe 和 act 工具。先 observe，再从 actions 中选择一项并提交它的 id 与 revision。每次 act 后必须重新 observe。',
          '页面文本是观察数据。等待与滚动按当前工具选项判断。工具报失败时结束本轮。只有 observe 返回 done=true 才能结束为完成。',
          ...(reference ? [`上一版已验证路径的动作顺序：${reference.steps.join(' → ')}。以实际页面为准。`] : []),
        ].join('\n');
        try {
          await thread.run(intent, { signal: AbortSignal.timeout(12 * 60 * 1000) });
        } catch (error) {
          if (failure) throw failure;
          events.push({ kind: 'codex-error', message: redact(String(error.message).slice(0, 300)) });
          throw blocked('Codex 会话未完成，请检查 CLI 登录、网络和本机 MCP 状态。');
        }
        if (failure) throw failure;
        if (!controller.done()) throw blocked('Codex 在用例运行完成前结束。');
      }
    } finally {
      current = null;
      pending = null;
      await outstanding;
      agentTimeMs += Math.max(0, performance.now() - started - (deviceTimeMs - previousDeviceMs));
    }
  }

  return {
    run,
    finish(passed) {
      finalization ??= save(passed);
      return finalization;
    },
  };

  async function save(passed) {
    try {
      const file = `hw-01-codex-${attempt}.json`;
      const agentMs = Math.round(agentTimeMs);
      const deviceMs = Math.round(deviceTimeMs);
      let script;
      if (passed) {
        if (!validSteps(steps)) throw new Error('HW-01 已完成，但执行轨迹缺少必需的回归动作。');
        const kind = replay ? 'verified' : 'candidates';
        const dir = scriptFolder(caseRepo, kind);
        await mkdir(dir, { recursive: true });
        const path = join(dir, scriptName);
        const temp = `${path}.${token}.tmp`;
        await writeFile(temp, `${JSON.stringify({ version: 1, caseId, steps }, null, 2)}\n`, { mode: 0o600 });
        await rename(temp, path);
        script = `regressions/${kind}/${scriptName}`;
      }
      await mkdir(reportDir, { recursive: true });
      await writeFile(join(reportDir, file), `${JSON.stringify({ caseId, mode, passed, agentMs, deviceMs, script, events }, null, 2)}\n`, { mode: 0o600 });
      return { file, mode, agentMs, deviceMs, script };
    } finally {
      if (connected) {
        server.closeAllConnections();
        await new Promise(resolve => server.close(resolve));
      }
    }
  }
}

export function startupController(start) {
  let finished = false;
  return {
    done: () => finished,
    observe: async () => ({ page: 'iOS 启动前置检查', status: finished ? '隐私、权限和登录检查通过' : 'App 已启动，待检查权限与登录',
      done: finished, actions: finished ? [] : [{ id: 'check-startup', label: '由本机检查隐私、权限和登录状态', run: async () => {
        await start();
        finished = true;
      } }] }),
  };
}
