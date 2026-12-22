import {AsyncLocalStorage} from 'node:async_hooks';
import {startDirectService} from './direct-service.mjs';
import {clean} from '../analysis/readers.mjs';

// Only an actual failure starts a handoff. Its category does not decide
// whether the Agent may inspect and recover the current page.
export function needsHandoff(reason,detail={}){
  if(reason==='fault' || reason==='incident' || reason==='exception')return true;
  if(reason==='assertion')return detail.check?.status!=='PASS';
  return false;
}
export function directHandoff({shared,device,lease,timing,context,enabled,progress=()=>({}),script=()=>({}),scheduler,record,tools,work,goal,log,start=startDirectService}){
  let running=false;
  async function run(reason,{detail={},owned=false,probe}={}){
    if(!needsHandoff(reason,detail) || running || !enabled() || owned!==lease.busy())return;
    const invoke=async()=>{
      const ctx=context();
      lease.assertOwner();
      let scriptPaused=false;
      let scriptStopped=false;
      const resumeScript=()=>{
        if(scriptPaused){timing.resumeScript?.();scriptPaused=false;}
      };
      try{
      const stopScript=timing.stopScript;
      if(stopScript){
        scriptPaused=true;
        const state=await stopScript({timeout:5000});
        const observed=timing.scriptState?.();
        const stopped=(state===true || state?.stopped===true)
          && (!observed || (observed.activeCommands===0 && observed.accepting===false));
        if(!stopped){
          log(`[主 Agent 直控] 脚本动作未完全停止，未取得设备控制权${observed ? `（在途 ${observed.activeCommands}）` : ''}`);
          return {scriptStopped:false,goalReached:false,restored:false,uncertain:false,actions:[],tools:[],denials:[]};
        }
        scriptStopped=true;
        log('[主 Agent 直控] 脚本动作已停止（在途 0），开始设备接管');
      }
      if(!enabled())return;
      if(!await device.foreground().catch(()=>false)){
        record({reason,step:ctx.stepId,status:'unavailable',verification:'unavailable',actions:[],calls:0,tokens:null,ms:0,
          explanation:'设备连接或被测 App 前台状态不可确认'});
        log('[主 Agent 直控] 设备或被测 App 前台状态不可确认，未操作设备');
        return;
      }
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
      const navigation=reason==='fault' && probe?detail.navigation:undefined;
      const turns=[];
      let service,trace,error,verified=false;
      const recheck=probe && AsyncLocalStorage.bind(async destinationOnly=>{
        lease.assertOwner();
        if(!enabled())return false;
        timing.invalidate?.();
        verified=Boolean(await Promise.resolve().then(()=>probe(destinationOnly)).catch(()=>false));
        return verified;
      });
      async function decide(goal){
        let turn;
        try{
          turn=await client.direct({endpoint:service.endpoint,goal,
            signal:AbortSignal.timeout(Math.max(1,deadline-Date.now()))});
        }finally{
          turns.push(turn);
          scheduler.charge(turn?.tokens??null);
        }
      }
      running=true;
      try{
        log(`[主 Agent 直控] ${reason} · ${operation.instruction??operation.action??ctx.stepId??ctx.caseId} · 脚本已暂停`);
        service=await start({session:device.session(),initialContext:device.uncertain()?'NATIVE_APP':device.context()||'NATIVE_APP',folder:device.folder,
          probe:recheck,navigation,
          tools,work,vision:process.env.IOS_AGENT_VISION!=='0',info:device.info(),deadline:deadline+10000,
          allowBusinessWrites:true});
        const plan={reason,goal,case:ctx.caseId,step:ctx.stepId,page:ctx.pageId,phase:ctx.phase,intent:ctx.intent,
          expected:ctx.expectedState,previousPage:ctx.previousPage,recentSteps:ctx.history,
          nextOperation:operation,followingStep,completed,writes,caseScript:script(),...detail};
        const task=JSON.stringify(plan)+' 你已接管本次异常的真机。先观察，再按完整用例脚本及当前进度探索、恢复页面。页面首屏没有目标时，先判断内容是否仍可向下滚动，使用 scroll_page 逐段向下探索并在每次滚动后重新读取页面，不要把“当前首屏未显示”当成“页面没有入口”。每次操作后重新读取页面。原脚本会独立检查目标；未确认前不要宣称通过。注意已有写入状态，避免重复产生订单或提交。可点击被测 App 内的支付入口和确认按钮；进入第三方支付 App 后立即停止，不执行真实扣款。登录凭据由宿主管理。';
        await decide(task);
        if(recheck && !verified)await recheck(false);
        // Keep the physical lease across model turns. A read-only turn may
        // need another prompt; a moved page may require several more steps.
        let previous=await service.progress?.(),unchanged=0;
        for(let round=1;round<8 && !verified && await service.canContinue?.() && enabled() &&
          await device.foreground().catch(()=>false) && deadline-Date.now()>1000;round++){
          if(recheck && await recheck(false))break;
          const skip=scheduler.admit();
          if(skip){log(skip);break;}
          log('[主 Agent 直控] 页面仍未通过原检查，继续当前设备接管');
          await decide(task+' 仍在同一次设备接管中。继续观察当前页面并执行下一步；若已经无法推进，停止。');
          const state=await service.progress?.();
          if(state && previous && state.moves===previous.moves)unchanged++;
          else unchanged=0;
          if(unchanged>=1)break;
          previous=state;
        }
        if(recheck && !verified)await recheck(false);
      }catch(e){error=e;}
      finally{
        if(service){try{trace=await service.close();}catch{device.timeout();}}
        timing.invalidate?.();running=false;
        if(verified && trace)trace.goalReached=true;
        if(trace)trace.scriptStopped=scriptStopped;
        const sum=key=>turns.length && turns.every(t=>Number.isSafeInteger(t?.[key]))?turns.reduce((n,t)=>n+t[key],0):undefined;
        record({reason,step:ctx.stepId,scriptStopped,nextOperation:operation,followingStep,...trace,inputTokens:sum('inputTokens'),outputTokens:sum('outputTokens'),ms:Date.now()-since,calls:turns.length,tokens:sum('tokens')??null,
          explanation:clean(turns.at(-1)?.explanation).slice(0,1000),verification:probe?'script':'unavailable',
          status:trace?.goalReached?'verified':error?'interrupted':!probe?'unverified':trace?.restored?'returned':'inspected'});
        log(`[主 Agent 直控] ${!service?'未取得控制权':!trace?'归还失败':'已归还'} · ${trace?.actions.length??0} 次操作`);
      }
      if(trace?.uncertain)device.timeout();
      if(trace?.uncertain)throw Object.assign(Error('设备状态不确定，停止接管'),{code:'RESTORE_FAILED'});
      if(error && !trace?.actions.length)log('[主 Agent 直控] 本次接管未完成，未重发设备操作');
      return trace;
      } finally { resumeScript(); }
    };
    return owned?invoke():timing.exclude(()=>lease.borrow(invoke));
  }
  return {run};
}
