import { resolveTarget, navigationName, navigationSpec } from '../locator/hybrid.mjs';
import { createHash, randomUUID } from 'node:crypto';
import { setTimeout as delay } from 'node:timers/promises';
import { traceStore } from './trace-store.mjs';
import { recorder } from '../recorder/action-recorder.mjs';

const hash = value => createHash('sha256').update(JSON.stringify(value)).digest('hex').slice(0, 24);
const locator = node => hash([node.role, node.label, node.context ?? '']);
const digest = value => typeof value === 'string' && /^[a-f0-9]{24}$/.test(value);
const segmentId = steps => `mcp-${hash(steps)}`;
const actions = new Set(['click_element', 'input_text', 'go_back', 'switch_context', 'scroll_page', 'verify_step', 'wait_for_element']);

export function mcpSegments({ repo, perform, view, context, views }) {
  const fresh = () => recorder({ platform: 'ios', source: 'mcp', caseId: 'pending' });
  let recording = fresh();
  const reset = () => { recording = fresh(); };
  const store = id => traceStore(repo, 'ios', id);
  const surface = id => id === 'NATIVE_APP' ? 'native' : 'web';
  const identified = (snapshot, node) => {
    const semantic = navigationName(node.label);
    return { surface: surface(snapshot.surface), page: hash(snapshot.page), target: locator(node),
      ...(semantic && !node.context ? { semantic, role: node.role } : {}) };
  };
  async function record(name, args) {
    if (!repo || !actions.has(name)) {
      if (name === 'launch_app' || name === 'get_playback_progress') reset();
      return perform(name, args);
    }
    const before = view();
    const node = before?.nodes[Number(args.id?.split('.')[1])];
    let route;
    if (name === 'switch_context' && args.id !== 'NATIVE_APP') {
      const selected = (await views()).find(item => item.id === args.id);
      if (selected) route = hash(selected.url || selected.title);
    }
    const result = await recording.perform(name, () => perform(name, args), response => {
      if (name === 'click_element' || name === 'input_text') return identified(before, node);
      if (name === 'go_back') return { surface: 'native' };
      if (name === 'scroll_page') return { surface: surface(context()), direction: args.direction };
      if (name === 'switch_context') return { surface: surface(args.id), ...(route ? { route } : {}) };
      if (!response.matched) return;
      const current = view();
      return identified(current, current.nodes[Number(response.elements[0].id.split('.')[1])]);
    });
    if (result.matched === false || recording.events.length > 32 || (name === 'switch_context' && surface(args.id) === 'web' && !route)) reset();
    if (name !== 'verify_step' || !result.matched) return result;
    const trace = recording.snapshot();
    reset();
    if (!trace.steps.some(s => ['click_element', 'input_text', 'scroll_page', 'go_back'].includes(s.action))) return result;
    trace.caseId = segmentId(trace.steps);
    const storage = store(trace.caseId);
    try {
      if (!await storage.read('verified')) await storage.write('candidates', trace);
      return { ...result, segment: trace.caseId };
    } catch { return { ...result, traceWarning: '未保存操作片段' }; }
  }
  async function replay({ id, keyword }) {
    reset();
    if (!repo || !/^mcp-[a-f0-9]{24}$/.test(id)) throw Error('无效的片段编号');
    const storage = store(id);
    const verified = await storage.read('verified');
    const trace = verified ?? await storage.read('candidates');
    const steps = trace?.steps;
    if (trace?.version !== 2 || trace.source !== 'mcp' || trace.platform !== 'ios' || trace.caseId !== id || !Array.isArray(steps)
        || steps.length > 32 || steps.at(-1)?.action !== 'verify_step' || segmentId(steps) !== id
        || !steps.every(step => actions.has(step.action) && ['native','web'].includes(step.surface))) throw Error('操作片段无效');
    if (steps.some(s => s.action === 'input_text') && !keyword) throw Error('请提供本次回放的搜索词');
    const recoveries = [];
    for (const step of steps) {
      const { action, surface: type } = step;
      if (action === 'switch_context') {
        const deadline = Date.now() + 12000;
        for (;;) {
          const matches = type === 'native' ? [{ id: 'NATIVE_APP' }] : (await views()).filter(v => hash(v.url || v.title) === step.route);
          if (matches.length === 1) {
            await perform(action, { id: matches[0].id });
            break;
          }
          if (matches.length > 1 || Date.now() >= deadline) throw Error('目标 WebView 缺失或不唯一');
          await delay(350);
        }
      } else if (action === 'go_back') await perform(action, {});
      else if (action === 'scroll_page') {
        if (surface(context()) !== type || !['up','down'].includes(step.direction)) throw Error('滚动页面不匹配');
        await perform(action, { direction: step.direction });
      } else {
        if (!digest(step.page) || !digest(step.target)) throw Error('缺少目标定位信息');
        const deadline = Date.now() + 5000;
        for (;;) {
          await perform(type === 'native' ? 'get_native_elements' : 'get_web_elements', {});
          const current = view();
          const click = action === 'click_element';
          const input = action === 'input_text';
          const matches = current.nodes.map((node, index) => ({ node, index })).filter(({node}) =>
            hash(current.page) === step.page && (input ? node.search : !click || node.clickable));
          let hit = matches.filter(({node}) => locator(node) === step.target);
          if (hit.length > 1 && (click || input)) throw Error('回放目标不唯一，已停止');
          if (!hit.length && !input && step.semantic && step.role && step.semantic !== 'dismiss') {
            const candidates = matches.filter(({node}) => !node.context && node.role === step.role);
            const spec = navigationSpec(step.semantic);
            if (spec.text) {
              const match = resolveTarget(candidates.map(item => ({ ...item.node, clickable: true })), spec);
              if (match.ambiguous) throw Error('回放同义目标不唯一，已停止');
              if (match.index != null) {
                hit = [candidates[match.index]];
                recoveries.push({ action, method: match.method, surface: type });
              }
            }
          }
          if (hit.length) {
            if (click || input) await perform(action, { id: `${current.key}.${hit[0].index}`, text: keyword });
            break;
          }
          if (Date.now() >= deadline) throw Error(`回放未匹配 ${action} 的目标`);
          await delay(300);
        }
      }
    }
    if (!verified) {
      await storage.write('verified', { ...trace, verifiedBy: randomUUID() });
      await storage.remove('candidates');
    }
    return { segment: id, verified: true, steps: steps.length, recoveries, localCalls: 0, localTokens: 0 };
  }
  return async (name, args) => {
    try { return await (name === 'replay_segment' ? replay(args) : record(name, args)); }
    catch (error) { reset(); throw error; }
  };
}
