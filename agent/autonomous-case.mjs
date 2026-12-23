import { tapwrightDevice } from './tapwright-device.mjs';
import { clean } from '../analysis/readers.mjs';

function text(value) {
  return clean(String(value ?? '')).replace(/\s+/g, ' ').trim().slice(0, 8000);
}

/**
 * Let one Agent-owned Tapwright-style session execute a complete case.
 * There is no checkpoint handoff and no return-to-script requirement. The
 * host still owns the physical lease and the final verifier decides pass/fail.
 */
export async function runAutonomousCase({ shared, device, testCase, fixture, script, requirements = [], goal,
  caseRepo, signal = AbortSignal.timeout(600000), verify, log = () => {} }) {
  if (!shared || !device || typeof device.session !== 'function') throw Error('缺少独占设备会话');
  const control = tapwrightDevice({
    session: device.session(), folder: device.folder, caseRepo,
    initialContext: device.context?.() || 'NATIVE_APP',
    onTimeout: device.timeout ?? (() => {}),
  });
  const client = await shared.connect({ device: control });
  const caseGoal = [
    `完整执行移动端测试用例：${text(testCase?.title || testCase?.id)}`,
    `业务目标：${text(goal || testCase?.title)}`,
    requirements.length ? `需求约束：${text(requirements.join('\n'))}` : '',
    `用例实现参考：${text(script)}`,
    '你独占当前设备控制权。从当前页面开始，自己观察、操作、处理业务弹窗和原生/H5 页面，直到完成整条用例。每个动作后重新观察。不要把任务交回脚本，也不要只恢复到某个检查点。',
    '结束时只根据设备证据和 verify 工具结果报告完成、失败或无法判定。宿主最终复核结果。',
  ].filter(Boolean).join('\n\n');
  log(`[Agent-owned case] ${testCase?.id || testCase?.title || 'case'} 开始`);
  try {
    const result = await client.run({
      device: control, goal: caseGoal, signal,
      verify: async () => Boolean(await verify?.()),
    });
    const passed = result.verified === true;
    log(`[Agent-owned case] ${passed ? '通过' : '失败或未确认'} · ${control.events.length} 个设备事件`);
    return { ...result, passed, events: control.events };
  } finally {
    await control.close();
  }
}
