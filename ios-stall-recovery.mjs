import { createHash, randomUUID } from 'node:crypto';
import { mkdir, readFile, rename, writeFile } from 'node:fs/promises';
import { join } from 'node:path';

const minimumIdle = 5000;
const maxCalls = 2;
const hash = value => createHash('sha256').update(value).digest('hex').slice(0, 24);
const allowed = ['dismiss-guide', 'dismiss-later', 'scroll-list', 'scroll-up', 'open-lesson-video', 'open-result-tab', 'inspect-submission'];
const labels = { 'dismiss-guide': '关闭引导', 'dismiss-later': '暂不处理提示', 'scroll-list': '向下查找', 'scroll-up': '向上查找', 'open-lesson-video': '使用已核对讲次和题号的播放视频讲解按钮',
  'open-result-tab': '打开原练习的结果标签', 'inspect-submission': '从真机复核本次作业提交状态' };

// Executed in the current WebView. Return only state flags and counts, never DOM content.
export function inspectWeb(action, allowScroll, expected) {
  if (document.visibilityState === 'hidden') return action ? false : {kind:'background', loading:true, actions:[]};
  const shown = el => {
    const box = el.getBoundingClientRect();
    const style = getComputedStyle(el);
    return box.width > 0 && box.height > 0 && box.bottom > 0 && box.top < innerHeight && box.left < innerWidth && box.right > 0 &&
      style.visibility !== 'hidden' && style.display !== 'none' && style.opacity !== '0';
  };
  const visible = (root, css) => [...root.querySelectorAll(css)].filter(shown);
  const dialogs = visible(document, '[role="dialog"],dialog[open],.van-popup,.van-dialog,.guide-modal,.guide-popup,.guide-mask,.school-popup');
  const choices = new Map();
  const loading = visible(document, '[aria-busy="true"],.van-loading,.van-skeleton,.tasks-skeleton,.loading-content,.accessory-loading,.accessory-skeleton').length > 0;
  let kind = 'content';
  let listPosition;
  let guideType;
  if (dialogs.length === 1) {
    const dialog = dialogs[0];
    const text = dialog.innerText || '';
    const guide = /引导|新手|使用说明|功能介绍|新功能|操作提示|完善.{0,8}(学校|学生|班级)信息|学校信息/.test(text);
    const sensitive = /支付|扣款|提交|删除|授权|隐私|登录|协议|订单|放弃|退出|验证码|权限|确认购买/.test(text);
    kind = guide && !sensitive ? 'guide' : 'unknown-dialog';
    if (kind === 'guide') {
      guideType = /学校|班级|学生/.test(text) ? 'profile' : 'tutorial';
      const buttons = visible(dialog, 'button,[role="button"],.van-popup__close-icon,[aria-label="关闭"],.close-btn').filter(el => {
        if (el.disabled || el.getAttribute('aria-disabled') === 'true') return false;
        const b = el.getBoundingClientRect();
        return el.contains(document.elementFromPoint(b.left + b.width / 2, b.top + b.height / 2));
      });
      for (const [id, pattern] of [['dismiss-guide', /^(关闭|关闭引导|关闭提示|×|我知道了|知道了|跳过|跳过引导)$/], ['dismiss-later', /^(稍后再说|暂不完善|以后再说)$/]]) {
        const matches = buttons.filter(el => pattern.test((el.getAttribute('aria-label') || el.innerText || '').trim()));
        if (matches.length === 1) choices.set(id, () => matches[0].click());
      }
    }
  } else if (!dialogs.length && !loading && allowScroll) {
    const lists = visible(document, '.learning-tasks,.session-container-native,.van-list,[role="list"],.course-list,.order-list');
    const containers = new Set(lists.map(el => {
      while (el && (el.scrollHeight <= el.clientHeight || !/auto|scroll/.test(getComputedStyle(el).overflowY))) el = el.parentElement;
      return el || document.scrollingElement;
    }));
    if (containers.size === 1) {
      const [list] = containers;
      listPosition = [list.scrollTop, list.scrollHeight, list.clientHeight];
      const distance = Math.max(1, Math.round(list.clientHeight * .75));
      if (list.scrollTop + list.clientHeight < list.scrollHeight - 2) choices.set('scroll-list', () => { list.scrollTop += distance; });
      if (list.scrollTop > 2) choices.set('scroll-up', () => { list.scrollTop -= distance; });
    }
  }
  const route = location.pathname + location.hash.split('?')[0];
  const signature = JSON.stringify([route, kind, dialogs.length, loading,
    document.querySelectorAll('button,[role="button"],.lesson-card,.accessory-group__row,.pad-block').length,
    [...choices.keys()], document.scrollingElement?.scrollTop, listPosition, guideType]);
  if (action) {
    if (signature !== expected || !choices.has(action)) return false;
    choices.get(action)();
    return true;
  }
  return { signature, route, kind, loading, actions: [...choices.keys()], guideType };
}

function nativeSnapshot(tree) {
  const visible = [...tree.matchAll(/<XCUIElementType(\w+)\b[^>]*\bvisible="true"[^>]*>/g)].map(([tag, type]) => ({
    type, name: tag.match(/\b(?:label|name)="([^"]*)"/)?.[1] ?? '', enabled: !tag.includes('enabled="false"'),
  }));
  const names = visible.map(el => el.name).join(' ');
  const guide = /新手引导|功能引导|新功能介绍|学校信息|完善学校|完善学生信息|完善班级信息/.test(names) &&
    !visible.some(el => /Alert|Sheet|SecureTextField/.test(el.type)) && !/支付|删除|确认提交|放弃|授权|隐私政策|验证码/.test(names);
  const buttons = visible.filter(el => el.type === 'Button' && el.enabled);
  const targets = {};
  if (guide) {
    for (const [id, pattern] of [['dismiss-guide', /^(我知道了|知道了|关闭|关闭引导|关闭提示|跳过引导|×)$/], ['dismiss-later', /^(稍后再说|暂不完善|以后再说)$/]]) {
      const matches = buttons.filter(el => pattern.test(el.name));
      if (matches.length === 1) targets[id] = matches[0].name;
    }
  }
  const loading = visible.some(el => el.type === 'ActivityIndicator' || /^(加载中|正在加载)[.…]*$/.test(el.name));
  const actions = Object.keys(targets);
  const guideType = guide ? (/学校|班级|学生/.test(names) ? 'profile' : 'tutorial') : undefined;
  return { kind: guide ? 'guide' : 'native', guideType, signature: hash(JSON.stringify(visible)), loading, actions, targets };
}

export function deviceProbe({ request, context }) {
  return async ({ scroll, tree }) => {
    const current = context();
    const web = current?.startsWith('WEBVIEW');
    const read = () => request('GET', '/source', null, 3000);
    const inspect = (action = '', expected = '') => request('POST', '/execute/sync', {
      script: `return (${inspectWeb.toString()})(...arguments);`, args: [action, scroll, expected],
    }, 3000);
    const state = web ? await inspect() : nativeSnapshot(tree ?? await read());
    const surface = web ? 'web' : 'native';
    return { ...state, surface, async execute(action) {
      if (context() !== current || !state.actions.includes(action)) return false;
      if (web) {
        if (!await inspect(action, state.signature)) return false;
      } else {
        const fresh = nativeSnapshot(await read());
        if (fresh.signature !== state.signature) return false;
        const name = fresh.targets[action];
        if (!name) return false;
        const controls = await request('POST', '/elements', { using: '-ios predicate string',
          value: `type == "XCUIElementTypeButton" AND visible == 1 AND enabled == 1 AND hittable == 1 AND (name == "${name}" OR label == "${name}")` }, 3000);
        const id = controls.length === 1 && controls[0]['element-6066-11e4-a52e-4f735466cecf'];
        if (!id) return false;
        await request('POST', `/element/${id}/click`, {}, 3000);
      }
      return true;
    } };
  };
}

const officialBase = 'https://api.openai.com/v1';
const defaultModel = 'gpt-6-sol';

function normalizeBase(value) {
  const url = new URL(value);
  if (url.protocol !== 'https:' || url.username || url.password || url.search || url.hash) throw new Error('无效的 AI 网关地址');
  return url.href.replace(/\/+$/, '').replace(/\/responses$/, '');
}

export async function chooseRecovery({ key, model, baseUrl = officialBase, summary, timeout, fetchImpl = fetch }) {
  const choices = [...summary.actions, 'stop'];
  const response = await fetchImpl(`${normalizeBase(baseUrl)}/responses`, {
    method: 'POST', redirect: 'error', signal: AbortSignal.timeout(Math.floor(timeout)),
    headers: { 'Content-Type': 'application/json', Authorization: `Bearer ${key}` },
    body: JSON.stringify({ model, store: false, max_output_tokens: 96, reasoning: { effort: 'none' },
      instructions: 'An iOS UI test has stalled. Choose one listed recovery: dismiss a blocking optional guide or scroll toward the expected list item. For play-lesson-video only, open-lesson-video selects the independently verified native play control of the same lesson and question. For verify-submission, prefer open-result-tab if available, otherwise inspect-submission reads the current status without resubmitting. Prefer down unless at the bottom. Choose stop if unsafe or irrelevant. Never infer a successful test.',
      input: JSON.stringify(summary), text: { format: { type: 'json_schema', name: 'recovery', strict: true,
        schema: { type: 'object', properties: { action: { type: 'string', enum: choices } }, required: ['action'], additionalProperties: false } } },
    }),
  });
  if (!response.ok) throw new Error(`HTTP ${response.status}`);
  const data = await response.json();
  if (data.status !== 'completed') throw new Error('incomplete');
  const content = data.output?.find(item => item.type === 'message')?.content;
  if (content?.length !== 1 || content[0].type !== 'output_text') throw new Error('invalid response');
  const { action } = JSON.parse(content[0].text);
  if (!choices.includes(action)) throw new Error('invalid action');
  return { action, tokens: Number(data.usage?.total_tokens) || 0 };
}

export async function readRecoveryConfig(tools, env = process.env) {
  try {
    let local;
    try { local = await readFile(join(tools, 'recovery.local.json'), 'utf8'); }
    catch (error) { if (error.code !== 'ENOENT') throw error; }
    if (local !== undefined) {
      const { key, baseUrl, model } = JSON.parse(local);
      if (!key?.trim() || !model?.trim() || !baseUrl) throw new Error('部分配置缺失');
      return { key: key.trim(), baseUrl: normalizeBase(baseUrl), model: model.trim() };
    }
    const model = env.IOS_RECOVERY_MODEL || defaultModel;
    if (env.OPENAI_API_KEY?.trim()) {
      return { key: env.OPENAI_API_KEY.trim(), model, baseUrl: normalizeBase(env.IOS_RECOVERY_BASE_URL || env.OPENAI_BASE_URL || officialBase) };
    }
    // The legacy key file was explicitly created for the official endpoint.
    return { key: (await readFile(join(tools, 'openai.key'), 'utf8')).trim(), model, baseUrl: officialBase };
  } catch (error) {
    if (error.code !== 'ENOENT') console.warn('本机 AI 配置无效，已关闭本次 API 调用。请重新运行「设置测试AI密钥.command」。');
    return { key: '' };
  }
}

export async function createRecovery({ id, caseRepo, key, probe, remaining, takeover, localFirst = false, canUseModel = () => true, decide = chooseRecovery,
  now = Date.now, clock = () => performance.now(), model = defaultModel, baseUrl = officialBase }) {
  if (!/^[a-zA-Z0-9_-]+$/.test(id)) throw new Error('无效的用例编码');
  const dir = join(caseRepo, 'regressions', 'recovery');
  const file = join(dir, `${id}.json`);
  let rules = [];
  let writable = true;
  let calls = 0;
  let tokens = 0;
  let disabled = !key;
  const events = [];
  const learned = new Map();
  const attempted = new Set();
  try {
    const saved = JSON.parse(await readFile(file, 'utf8'));
    if (saved.version !== 1 || saved.caseId !== id || !Array.isArray(saved.rules) || saved.rules.some(rule =>
      !allowed.includes(rule.action) || !/^[a-f0-9]{24}$/.test(rule.when))) throw new Error('invalid rules');
    rules = saved.rules;
  } catch (error) {
    if (error.code !== 'ENOENT') {
      writable = false;
      events.push('本地恢复脚本无法解析，已保留原文件');
    }
  }
  function checkpoint(step, { scroll = false, goal = 'navigation', videoProbe, resultProbe } = {}) {
    const video = id === 'hw-02' && goal === 'play-lesson-video' && typeof videoProbe === 'function';
    const result = ['hw-01', 'hw-05'].includes(id) && goal === 'verify-submission' && typeof resultProbe === 'function';
    let reason;
    const note = message => {
      if (reason === message || events.length > 30) return;
      reason = message;
      events.push(message);
      console.log(message);
    };
    let started = clock();
    let lastProgress;
    let finished = false;
    let previous;
    let sampleAt = 0;
    const stepId = hash(step);
    const pending = [];
    const agent = !result && takeover?.checkpoint(step, {goal,scroll});
    let triedLocal=false;
    return {
      async stalled({ progress, tree, deadline = Infinity, check } = {}) {
        if (finished) return;
        if (Number.isFinite(deadline)) deadline=Date.now()+(deadline-now());
        if (!localFirst && disabled && !rules.length) { if (video || result) note('未启用 AI 且没有已保存的恢复规则'); return; }
        if (progress !== undefined && progress !== lastProgress) {
          lastProgress = progress;
          started = clock();
          previous = undefined;
          return;
        }
        if (clock() - started < minimumIdle || clock() < sampleAt) return;
        const budget = () => Math.min(remaining(15_000), deadline - Date.now());
        if (budget() < 1200) return;
        if (agent && triedLocal) {
          finished=true;
          return agent.recover({deadline,check});
        }
        let state;
        try { state = result ? await resultProbe() : video ? await videoProbe() : await probe({ scroll, tree }); }
        catch (error) {
          if (error.webdriverError === 'invalid session id') throw error;
          if (agent) {
            finished=true;
            return agent.recover({deadline,readOnly:true});
          }
          note('AI 未介入，无法读取恢复所需的页面状态');
          finished = true;
          return;
        }
        if (!state) return;
        const actions = state.actions.filter(action => {
          if (!allowed.includes(action)) return false;
          if (result) return ['open-result-tab', 'inspect-submission'].includes(action);
          if (video) return action === 'open-lesson-video';
          return ['dismiss-guide', 'dismiss-later', 'scroll-up', 'scroll-list'].includes(action);
        });
        if (agent && !actions.length) {
          if (state.loading) return;
          finished = true;
          return agent.recover({deadline,check});
        }
        if (!actions.length) { note(video ? 'AI 未介入，未找到与当前讲次、题号匹配的播放按钮' : 'AI 未介入，当前页面无可用的恢复动作'); started = clock(); previous = undefined; return; }
        const fingerprint = hash(JSON.stringify([state.surface, state.signature, actions]));
        if (fingerprint !== previous) { previous = fingerprint; sampleAt = clock() + 600; return; }
        const when = hash(JSON.stringify([stepId, state.surface, state.route, state.kind, state.guideType, actions]));
        if (attempted.has(when)) { finished = true; return; }
        const saved = rules.find(rule => rule.when === when && actions.includes(rule.action));
        const available = budget();
        // A guide can be dismissed locally only after two stable observations and a fresh hit check.
        const local = localFirst && !state.loading && (state.kind === 'guide' && state.guideType
          ? ['dismiss-later', 'dismiss-guide'].find(a => actions.includes(a))
          : video && actions.includes('open-lesson-video') ? 'open-lesson-video' : undefined);
        const selected = saved?.action ?? local;
        if (agent && !selected) {
          if (state.loading) return;
          finished=true;
          return agent.recover({deadline,check});
        }
        if (!selected && !canUseModel()) { note('本地回放未匹配安全动作，保持零模型调用'); return; }
        if (!selected && (calls >= maxCalls || disabled || available < 2200)) {
          note(`AI 未介入，${calls >= maxCalls ? '已达到本条用例请求上限' : disabled ? 'AI 不可用' : '剩余页面时间不足'}`);
          return;
        }
        finished = true;
        attempted.add(when);
        let action = selected;
        if (!selected) {
          calls++;
          console.log(`页面停滞，调用 AI 选择恢复动作（${calls}/${maxCalls}）`);
          try {
            const decision = await decide({ key, model, baseUrl, timeout: Math.min(8000, available - 1000),
              summary: { surface: state.surface, goal, kind: state.kind, guide: state.guideType, loading: Boolean(state.loading), actions } });
            action = decision.action;
            tokens += decision.tokens || 0;
          } catch (error) {
            disabled = true;
            const code = /^HTTP \d{3}$/.test(error.message) ? error.message : '超时、网络异常或响应无效';
            events.push(`AI 请求未完成（${code}），继续按原脚本检查`);
            console.warn(events.at(-1));
            return;
          }
        }
        if (!actions.includes(action) || budget() < 500) { events.push('没有可执行的恢复动作'); return; }
        const source = saved ? '本地脚本' : local ? '本地自愈' : 'AI';
        if (!await state.execute(action)) {
          events.push(`${source}选择的控件已变化，取消操作`);
          return agent?.recover({deadline,check});
        }
        if (agent && selected && !video) {
          // A guide may reveal a second obstacle. Let the caller recheck before escalation.
          triedLocal=true;finished=false;started=clock();
        }
        events.push(`${source}执行了「${labels[action]}」`);
        console.log(events.at(-1));
        if (!saved) pending.push({ when, step: stepId, surface: state.surface, goal, kind: state.kind, guide: state.guideType, action });
        return true;
      },
      passed() { agent?.passed(); for (const rule of pending) learned.set(rule.when, rule); },
    };
  }
  return { checkpoint, exception:takeover?.exception, async finish(passed) {
    let script;
    if (passed && writable && learned.size) {
      const temp = `${file}.${randomUUID()}.tmp`;
      try {
        await mkdir(dir, { recursive: true });
        const merged = [...rules.filter(rule => !learned.has(rule.when)), ...learned.values()];
        await writeFile(temp, JSON.stringify({ version: 1, caseId: id, rules: merged }, null, 2) + '\n', { flag: 'wx', mode: 0o600 });
        await rename(temp, file);
        script = `regressions/recovery/${id}.json`;
        console.log(`恢复动作已写入 ${script}`);
      } catch { events.push('保存恢复脚本失败，请检查用例仓库写入权限'); }
    }
    const agent = await takeover?.finish();
    return { calls:calls+(agent?.calls??0), tokens:tokens+(agent?.tokens??0), events, script, model, configured: Boolean(key), agent };
  } };
}
