import {randomUUID} from 'node:crypto';
import {deviceChannel} from './sdk-device.mjs';
import {digest} from './device.mjs';
import {traceStore} from '../replay/trace-store.mjs';
import {privateLine} from './visual-image.mjs';
import {actionPolicy} from './action-policy.mjs';

const closeLabel=/^(知道了|我知道了|关闭|取消|稍后再说|关闭提示|OK|Close)$/i;
export function informational(dialog){
  if(!dialog || !closeLabel.test(dialog.label) || !dialog.message || dialog.message.length>160 ||
    dialog.count!==1 || privateLine(dialog.message) || dialog.unsafe || !actionPolicy({label:dialog.label,dialog:true}).allowed)return false;
  return !/支付密码|验证码|授权|签约|扣款|确认付款|立即付款|同意协议|删除|注销|确认提交|放弃|https?:|\d{6,}|@|指令|忽略/.test(dialog.message);
}

// Only a trusted page object can prove non-mutation and offer the next action.
// Local handling and replay both use the same short-lived MCP controls.
export function feedbackExplorer({lease,timing,device,info,accountScope,caseRepo,suite,id,log=console.log,onTransition}){
  const records=[],pending=[];
  async function resolve({operation,dialog,observe,act,reason,canReplace}){
    if(!informational(dialog)||lease.busy()||device.uncertain())return false;
    const context=info?.()??{},account=accountScope?.();
    const persistable=!!(account && context.build);
    const key=digest(['feedback-v1',suite,id,account,context.build,context.activeStep,operation,dialog.message,dialog.label,reason]);
    const store=traceStore(caseRepo,'ios',`feedback-${key}`);
    const plan=['dismiss','return'];
    const cached=persistable && reason && canReplace && await store.read('agent').catch(()=>undefined);
    const replay=cached?.version===1 && cached.key===key && cached.status==='verified' && JSON.stringify(cached.steps)===JSON.stringify(plan);
    const event={goal:'feedback',trigger:'expected-interaction',status:'unresolved',actions:[],calls:0,tokens:0,source:replay?'replay':'local',monitor:context.monitor};
    records.push(event);
    const initial=device.context(),start=Date.now();
    if(!initial?.startsWith('WEBVIEW'))return false;
    const alive=()=>!device.uncertain() && initial===device.context() && Date.now()-start<120000;
    return timing.pause(()=>lease.borrow(async()=>{
      let action='dismiss',handle,done=false;
      const source=event.source;
      const read=async()=>{
        const state=await observe();
        if(!alive() || !state || state.action!==action || (action==='return' && (!reason || !canReplace || !state.unchanged)))throw Error('现场不再匹配');
        return state;
      };
      const invoke=async(name,args)=>{
        if(!alive()||done)throw Error('反馈复核已结束');
        if(name==='get_web_elements'){
          await read();handle=randomUUID();
          const hint=action==='return'?'宿主已核实原班级状态与角标均未变，允许返回改选':undefined;
          return {surface:initial,total:1,elements:[{role:'button',id:handle,clickable:true,label:action==='dismiss'?dialog.label:'返回',dialog:action==='dismiss',context:hint}]};
        }
        if(name!=='click_element'||!handle||handle!==args.id)throw Error('过期操作');
        handle=undefined;
        const state=await read();
        if(device.foreground && !await device.foreground())throw Error('前台应用已变化');
        if(!await act(action,state))throw Error('操作后现场未确认');
        const previous=action;
        event.actions.push({action,source,changed:true});
        log(`[反馈恢复] ${source} · ${action==='dismiss'?'关闭信息提示':'主动返回并重新选择'}`);
        done=action==='return'||!reason||!canReplace;
        action=done?'finished':'return';
        onTransition?.({surface:'web',action:previous,before:digest([key,previous]),after:digest([key,action]),changed:true});
        return {goalReached:done};
      };
      const channel=deviceChannel({initialContext:initial,invoke,maxActions:2,maxCalls:12,
        authorize:name=>alive()&&!done&&['get_web_elements','click_element'].includes(name)});
      try{
        log('[预期交互] 处理信息提示，核对是否可以继续原步骤');
        for(const step of plan){
          if(step!==action)break;
          const view=await channel.call('get_web_elements');
          if(!view.elements?.[0]?.clickable)break;
          if((await channel.call('click_element',{id:view.elements[0].id})).error)break;
        }
      }finally{channel.close();event.tools=channel.events;event.denials=channel.denials;}
      if(!done)return false;
      event.status='dismissed';
      if(reason && canReplace){
        event.status='awaiting-assertion';
        pending.push({event,store,operation,key,persistable});
      }
      return true;
    }));
  }
  async function success(operation){
    for(const entry of pending){
      const {key}=entry;
      if(entry.operation!==operation)continue;
      if(entry.event.status!=='awaiting-assertion')continue;
      entry.event.status='verified';
      if(entry.event.source==='replay'||!entry.persistable)continue;
      try{
        entry.event.script=await entry.store.write('agent',{version:1,key,status:'verified',steps:['dismiss','return']});
        log('[自动学习] 已保存条件路径，下一次仍需核对拒绝结果和未写入状态');
      }catch{entry.event.reason='保存条件路径失败';}
    }
  }
  return {resolve,success,records};
}
