// Only these codes can leave the diagnostic channel. A diagnosis never authorizes a tap.
const findings = {
  'business-mismatch':'实际结果与用例预期不一致，核对业务规则和测试数据',
  'locator-miss':'可能未定位到目标，核对控件可见性及定位条件',
  'hidden-controls':'播放器控件不可见，核对片尾进度和当前页面',
  'overlay':'页面可能被遮挡，核对弹层和原操作目标',
  'loading':'页面仍在加载，核对请求状态及等待条件',
  'driver':'设备命令或连接状态不确定，不追加操作',
  'unknown':'证据不足，保留原始失败供复查',
};
const identifier = value => typeof value==='string' && /^[a-z][a-z-]{0,60}$/.test(value) ? value : undefined;
function classify(error) {
  if (/BSErrorCodeDescription=Locked|reason: Locked|device was not, or could not be, unlocked/i.test(error?.message)) return 'device-locked';
  if (['TypeError','ReferenceError','RangeError','SyntaxError'].includes(error?.name))return 'script';
  if (error?.code==='IOS_PAYMENT_HANDOFF')return 'handoff';
  if (error?.code==='UI_UNSTABLE')return 'page-unstable';
  if (error?.code==='RESTORE_FAILED')return 'restore';
  if (error?.code==='HW_TOPIC_UNRECOGNIZED') return 'topic-unrecognized';
  if (error?.webdriverError==='invalid session id') return 'session-lost';
  if (/TimeoutError|AbortError/.test(error?.name) || /超时|超过 \d+ 秒|耗时 \d+/.test(error?.message)) return 'timeout';
  if (error?.code==='OPERATION_FEEDBACK')return 'operation-feedback';
  if (error?.code==='ERR_ASSERTION') return 'assertion';
  if (error?.code==='WEBVIEW_UNAVAILABLE') return 'webview-unavailable';
  if (/控件|未找到|定位/.test(error?.message)) return 'locator';
  return 'exception';
}

// After stack unwinding the Agent may investigate, but cannot claim a pass.
export function exceptionHandler({report,lease,observe,info,clock,pause,diagnose,uncertain,log,incident}) {
  const seen=new WeakSet();
  report.diagnostics=[];
  return async function exception(error,{capture,startup=false}={}) {
    if (!error || typeof error!=='object' || seen.has(error)) return false;
    seen.add(error);
    const started=clock();
    const reason=classify(error);
    const item={reason,status:'failed',calls:0,tokens:0,source:'local',finding:'unknown'};
    report.diagnostics.push(item);
    try {
      if (lease.busy()) {item.detail='设备控制权尚未归还，跳过重复接管';return false;}
      const evidence=await capture?.();
      if (/^evidence\/failure-\d+\.png$/.test(evidence?.screenshot)) item.screenshot=evidence.screenshot;
      const context=info();
      item.step=identifier(context.activeStep);
      if(incident){
        item.source='sdk';
        const result=await pause(()=>incident({...item,startup,error}));
        item.detail=`主 Agent 异常复核 · ${result??'INSUFFICIENT_EVIDENCE'}`;
        return false;
      }
      if (reason==='device-locked') {
        item.finding='driver';item.detail='设备已锁屏，iOS 拒绝启动应用。解锁后重新执行';return false;
      }
      if (startup || ['script','handoff','restore'].includes(reason) || reason==='session-lost' || ['IOS_TEST_BLOCKED','IOS_CODEX_BLOCKED'].includes(error.code)) {
        item.detail='启动、环境或会话异常，仅保存本地证据';
        if (reason==='session-lost') item.finding='driver';
        return false;
      }
      const business=reason==='topic-unrecognized';
      if (business) {
        item.finding='business-mismatch';
        item.detail='已提交一次，预期判错，实际未识别到题目。保留失败，禁止重拍或重复提交';
      }
      const deadline=clock()+10000;
      const state=await pause(()=>lease.borrow(()=>observe('navigation',{readOnly:uncertain(),budget:()=>deadline-clock()})));
      const {surface,page,kind:screen,nativeControls,webControls}=state.summary;
      item.observation={surface,page,kind:screen,nativeControls,webControls};
      if (uncertain() || screen==='unconfirmed') {item.finding='driver';item.detail='仅通过 WDA 复核现场，未确认前一条命令结果';return false;}
      if (screen==='protected' && !business) {item.detail='受保护页面，仅保留本地证据';return false;}
      if (!business && ['intro','dialog'].includes(screen)) item.finding='overlay';
      else if (!business && screen==='loading') item.finding='loading';
      else if (reason==='locator') item.finding='locator-miss';
      const summary={reason,step:item.step,expected:business?'wrong-answer':identifier(context.expected),
        previous:identifier(context.previousPage),current:identifier(context.currentPage),...item.observation,
        prior:Array.isArray(context.recentSteps)?context.recentSteps.slice(-4).map(identifier).filter(Boolean):[],
        evidence:state.signals,
        actions:Object.keys(findings)};
      await pause(()=>diagnose(item,summary,business?undefined:state.layout,state.signature));
    } catch {
      item.detail??='现场复核或诊断未完成，保留原始失败';
    } finally {
      item.durationMs=clock()-started;
      item.message=item.detail??findings[item.finding];
      if (item.suggestion) item.advice=findings[item.suggestion];
      log(`[异常诊断] ${reason} · ${item.status} · ${item.message}${item.advice?' · 模型建议 '+item.advice:''}`);
    }
    return false;
  };
}
