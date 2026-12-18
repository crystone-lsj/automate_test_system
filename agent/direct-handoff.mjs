import {AsyncLocalStorage} from 'node:async_hooks';
import {startDirectService} from './direct-service.mjs';
import {clean} from '../analysis/readers.mjs';

// Seeing a screen or a new button is not a failed business check. Admit only
// unresolved operations. A failed restore cannot itself start a new handoff.
export function needsHandoff(reason,detail={}){
  if(detail.check?.status==='PASS' || detail.check?.status==='FAIL')return false;
  if(reason==='fault')return true;
  if(reason==='assertion')return detail.check?.status==='UNKNOWN';
  return reason==='incident' && ['locator','page-unstable','webview-unavailable','operation-feedback','wait-failed','timeout'].includes(detail.failure);
}
export function directHandoff({shared,device,lease,timing,context,enabled,progress=()=>({}),scheduler,record,tools,work,goal,log,start=startDirectService}){
  let running=false;
  async function run(reason,{detail={},owned=false,probe}={}){
    if(!needsHandoff(reason,detail) || running || !enabled() || owned!==lease.busy())return;
    const invoke=async()=>{
      const ctx=context();
      lease.assertOwner();
      if(!enabled() || device.uncertain() || !await device.foreground())return;
      // A late page transition may already have restored the goal during
      // capture/local recovery. Recheck only the suspended read, never a write.
      if(probe && await probe().catch(()=>false))return {goalReached:true,actions:[]};
      const client=await shared.connect().catch(()=>undefined);
      if(!client){log('[主 Agent 直控] 连接不可用，未操作设备');return;}
      if(!client.direct)return;
      const problem=scheduler.admit();if(problem){log(problem);return;}
      const ms=Math.min(600000,Math.max(5000,Number(process.env.IOS_AGENT_SDK_TIMEOUT_MS)|| 240000));
      const {nextOperation,followingStep,completed,writes}=progress();
      const operation=nextOperation??{action:ctx.stepId??ctx.pageId,expected:ctx.expectedState??detail.expected??detail.target};
      const since=Date.now(),deadline=since+ms;
      let service,turn,trace,error;
      running=true;
      try{
        log(`[主 Agent 直控] ${reason} · ${operation.instruction??operation.action??ctx.stepId??ctx.caseId} · 脚本已暂停`);
        service=await start({session:device.session(),initialContext:device.context()||'NATIVE_APP',folder:device.folder,
          probe:probe && AsyncLocalStorage.bind(async()=>{
            if(!enabled() || device.uncertain())return false;
            timing.invalidate?.();
            return Boolean(await probe());
          }),
          tools,work,vision:process.env.IOS_AGENT_VISION!=='0',info:device.info(),deadline:deadline+10000});
        const plan={reason,goal,case:ctx.caseId,step:ctx.stepId,page:ctx.pageId,expected:ctx.expectedState,
          nextOperation:operation,followingStep,completed,writes,...detail};
        turn=await client.direct({endpoint:service.endpoint,goal:JSON.stringify(plan)+
          ' 只补齐 nextOperation 缺失的证据或恢复它的前置条件。followingStep 由原脚本执行，禁止提前执行。目标已满足或脚本可继续时立即交还。',
          signal:AbortSignal.timeout(Math.max(1,deadline-Date.now()))});
      }catch(e){error=e;}
      finally{
        if(service){try{trace=await service.close();}catch{device.timeout();}}
        timing.invalidate?.();running=false;
        scheduler.charge(turn?.tokens??null);
        record({reason,step:ctx.stepId,nextOperation:operation,followingStep,...trace,inputTokens:turn?.inputTokens,outputTokens:turn?.outputTokens,ms:Date.now()-since,calls:turn||service?1:0,tokens:turn?.tokens??null,
          explanation:clean(turn?.explanation).slice(0,1000),status:trace?.goalReached?'verified':error?'interrupted':trace?.restored?'returned':'inspected'});
        log(`[主 Agent 直控] ${!service?'未取得控制权':!trace?'归还失败':'已归还'} · ${trace?.actions.length??0} 次操作`);
      }
      if(trace?.uncertain)device.timeout();
      if(device.uncertain())throw Object.assign(Error('设备状态不确定，停止接管'),{code:'RESTORE_FAILED'});
      if(error && !trace?.actions.length)log('[主 Agent 直控] 本次接管未完成，未重发设备操作');
      return trace;
    };
    return owned?invoke():timing.exclude(()=>lease.borrow(invoke));
  }
  return {run};
}
