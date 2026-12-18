import { isDeepStrictEqual } from 'node:util';
import { recorder } from '../recorder/action-recorder.mjs';
import { deviceAdapter } from '../adapters/device.mjs';
import { traceStore } from './trace-store.mjs';

const describe = ({ action, expect, params = [] }, route) => ({ action, expect, params, route });
function compatible(trace, platform, id, plan, kind) {
  if (!trace || trace.version !== 2 || trace.platform !== platform || trace.caseId !== id || trace.source !== 'appium'
      || typeof trace.runId !== 'string' || !Array.isArray(trace.steps) || !trace.steps.length
      || (kind === 'fragments' ? trace.steps.length >= plan.length : trace.steps.length !== plan.length)
      || (kind === 'verified' && (!trace.verifiedBy || trace.verifiedBy === trace.runId))) return false;
  return trace.steps.every((step, i) => step && (plan[i].routes ?? ['default']).includes(step.route)
    && isDeepStrictEqual(step, describe(plan[i], step.route)));
}

// Plans are trusted case code. Paths are data: ordered actions, fixture keys, allowed routes and expected outcomes.
export async function executeCase({ repo, platform, testCase, fixture, app, reset, offline, report, mode = 'auto', onStep = () => {}, beforeTool, afterTool, choosePath }) {
  const id = testCase.id;
  const store = traceStore(repo, platform, id);
  let plan = testCase.plan(app(), fixture);
  let history, origin;
  const validatePlan = () => {
    if (!plan.length || new Set(plan.map(step => step.action)).size !== plan.length ||
        plan.some(step => !step.action || !step.expect || typeof step.run !== 'function')) throw Error('操作步骤缺失或重名');
  };
  validatePlan();
  report.events = [];
  report.warnings = [];
  const persist = async fn => {
    try { return await fn(); } catch { report.warnings.push('轨迹写入失败，保留业务执行结果'); }
  };
  if (mode !== 'record') {
    for (const kind of ['verified', 'candidates', 'fragments']) {
      try {
        const trace = await store.read(kind);
        if (trace === undefined) continue;
        if (!compatible(trace, platform, id, plan, kind)) throw Error('不兼容');
        history = trace;
        origin = kind;
        break;
      } catch { report.warnings.push(`${kind} 轨迹不可读或与当前断言不匹配，已跳过`); }
    }
  }
  if(history && choosePath && !await choosePath(origin,history.steps.map(s=>s.action))){
    history=undefined;origin=undefined;
    report.warnings.push('主 Agent 选择按当前脚本重新执行');
  }
  report.origin = origin ?? 'script';
  if (history) offline(true);
  console.log(`${id} · ${origin ? '本地回放 ' + origin : '录制原始脚本'}`);
  for (;;) {
    const log = recorder({ platform, caseId: id, source: 'appium' });
    const device = deviceAdapter(platform, Object.fromEntries(plan.map(step => [step.action, step.run])));
    let barrier = false;
    let safePrefix;
    let index = 0;
    try {
      for (const step of plan) {
        onStep({action:step.action,expected:step.expect,prior:log.events.filter(item=>item.passed).slice(-4).map(item=>item.action)});
        const next=plan[index+1];
        await beforeTool?.({action:step.action,expect:step.expect,instruction:step.instruction,barrier:!!step.barrier,
          following:next && {action:next.action,expect:next.expect,instruction:next.instruction,barrier:!!next.barrier},
          remaining:plan.slice(index).map(s=>s.action)});
        const saved = history?.steps[index];
        if (step.barrier && !barrier) {
          barrier = true;
          safePrefix = log.snapshot();
        }
        const params = Object.fromEntries((step.params ?? []).map(key => [key, fixture[key]]));
        await log.perform(step.action, async () => {
          const route = (await device.execute(saved?.action ?? step.action, { ...params, route: saved?.route })) ?? 'default';
          if (!(step.routes ?? ['default']).includes(route) || (saved && route !== saved.route)) {
            throw Object.assign(Error('本轮实际操作路径与历史不符'), { code: 'TRACE_MISS' });
          }
          return route;
        }, route => describe(step, route));
        afterTool?.(step.action);
        index++;
      }
    } catch (error) {
      report.events.push(...log.events);
      report.failedAt = plan[index].action;
      const prefix = safePrefix ?? log.snapshot();
      if (prefix.steps.length && !history) await persist(() => store.write('fragments', prefix));
      if (!history || barrier || error.code !== 'TRACE_MISS') throw error;
      report.fallback = '导航路径已变化，重启后执行一次原脚本';
      console.warn(report.fallback);
      await persist(async () => {
        await store.write('disabled', history);
        await store.remove(origin);
      });
      await reset();
      plan = testCase.plan(app(), fixture);
      validatePlan();
      history = undefined;
      offline(false);
      continue;
    }
    report.events.push(...log.events);
    const trace = log.snapshot();
    if (history && origin === 'verified') {
      report.path = store.path(origin);
      report.result = '已验证路径回放通过';
    } else if (history && origin === 'candidates') {
      report.path = await persist(() => store.write('verified', { ...history, verifiedBy: trace.runId }));
      if (report.path) {
        await persist(() => store.remove('candidates'));
        report.result = '独立验证通过，已升级';
      }
    } else {
      report.path = await persist(() => store.write('candidates', trace));
      if (report.path) {
        report.result = '已录制候选路径';
        if (mode === 'record') await persist(async () => {
          const previous = await store.read('verified');
          if (!previous) return;
          await store.write('disabled', previous);
          await store.remove('verified');
        });
      }
    }
    if (report.path) await persist(() => store.remove('fragments'));
    return;
  }
}
