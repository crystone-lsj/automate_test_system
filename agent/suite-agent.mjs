import {coveragePlanner} from './coverage-planner.mjs';
import {clean as cleanBusiness} from '../analysis/readers.mjs';
import {acceptsAction,visualCommand} from './visual-actions.mjs';
import { sdkSession } from './provider.mjs';
import { digest } from './device.mjs';

const classifications=['NORMAL_VARIANT','NEW_SCENARIO','SCRIPT_ERROR','LOCATOR_ERROR','TEST_DATA_ERROR','FRONTEND_DEFECT','BACKEND_DEFECT','BRIDGE_ERROR','ENVIRONMENT_ERROR','REQUIREMENT_CONFLICT','INSUFFICIENT_EVIDENCE'];
const blocked=message=>Object.assign(Error(message),{code:'IOS_CODEX_BLOCKED'});
const code=value=>/^[a-zA-Z0-9_.:-]{1,96}$/.test(value??'')?value:undefined;
const safeTitle=text=>String(text??'').replace(/https?:\/\/\S+|\d{6,}|[\r\n]/g,' ').slice(0,120);

export function executionMode({mode='auto',provider='sdk',offline=false,key,limit}) {
  if(mode==='script')return 'script';
  const available=!offline && !!key && ['sdk','auto'].includes(provider) && limit!==0;
  if(['agent','agent-owned'].includes(mode) && !available)throw blocked('Agent 主导模式需要 SDK 网关密钥及联网权限');
  if(!['agent','agent-owned','auto','recovery','replay'].includes(mode))throw blocked('未知 IOS_CODEX_MODE');
  return available && ['agent','agent-owned','auto'].includes(mode)?'agent':'recovery';
}

// All data and executable functions stay in the host. The SDK chooses identifiers
// from a revision-bound tool menu. A decision never supplies arguments or a verdict.
export function suiteAgent({suite,config,scheduler,business,proactive=true,exploration=!!business,connect=sdkSession,log=console.log,goal=suite.title}) {
  let session,closed=false,current,memory;
  const history=[],pending=[];
  const coverage=exploration?coveragePlanner({decide,log,variants:business?.memoryRules,attempt:(...args)=>memory?.attempt(...args)}):undefined;
  const record=event=>{pending.push(event);log(`[主 Agent] ${event.phase} · ${event.action} · ${(event.elapsedMs/1000).toFixed(1)} 秒`);};
  async function decide(phase,actions,detail={},image) {
    if(closed)throw blocked('本轮 Agent 会话已结束');
    const summary={suite:code(suite.id),goal:safeTitle(goal),phase,
      history:history.slice(-12),coverage:coverage?.plan(),memory:memory?.context(),...detail,actions:[...actions,'stop']};
    const skip=scheduler.admit();if(skip)throw blocked(skip);
    const started=performance.now();
    let turn;
    try {
      session??=await connect({...config,business,mode:'sdk'});
      turn=await session.decide({planning:true,summary,image,signal:AbortSignal.timeout(120000)});
    }catch(error){
      scheduler.charge(null);record({phase,action:'unavailable',tokens:null,elapsedMs:Math.round(performance.now()-started)});
      throw blocked('主 Agent 未完成本轮决策，停止当前任务，未补执行脚本');
    }
    scheduler.charge(turn.tokens);
    const action=acceptsAction(summary,turn.action)?turn.action:'invalid';
    record({phase,action,elapsedMs:Math.round(performance.now()-started),surface:summary.screen?.surface,visual:image?(summary.screen?.crop?'crop':'full'):undefined,tokens:turn.tokens??null,inputTokens:turn.inputTokens,outputTokens:turn.outputTokens});
    if(action==='stop'||action==='invalid')throw blocked(action==='stop'?'主 Agent 请求停止，原验收条件尚未完成':'拒绝未注册的执行动作');
    if(phase==='diagnosis' || ['incident','assertion-review'].includes(phase) && action.startsWith('classify:'))business?.explain?.(cleanBusiness(turn.explanation).slice(0,1200));
    return action;
  }
  return {
    async startup(action,state){
      if(!current || !['resume-phone','resume-password','password-login'].includes(action))throw blocked('启动工具不可用');
      const observed={form:!!state.form,phoneMatches:!!state.phoneMatches,passwordReady:!!state.passwordReady,enabled:!!state.enabled};
      if(!observed.form || (action!=='password-login' && !observed.phoneMatches) ||
        (action==='resume-password' && (!observed.passwordReady || !observed.enabled)))throw blocked('登录状态未通过复核');
      if(action==='password-login' && current.startupAuthorized){
        current.startupAuthorized=false;
        log('[启动] 按启动计划执行本地密码登录');
        return;
      }
      await decide('startup',[`script:${action}`],{observed});
    },
    transition(edge){
      coverage?.transition(edge);
      memory?.attempt({surface:edge.surface,page:edge.before},edge.action,edge.changed?'performed':'same-page',edge.after);
    },
    coverage:()=>coverage?.report(),
    async explore({inspect,inspectStable,operate,ledger,step,state}){
      if(!coverage || !current || current.paused || !inspect || !operate)return;
      const writes=ledger?.()??{};
      if(Object.keys(writes).length)return;
      return coverage.explore(await inspect(),{inspect,inspectStable,operate,step,state,ledger:writes});
    },
    bindMemory(store){memory=store;business?.bindMemory?.(store);},
    async select(cases){
      // Stateful suites establish empty states before creating any orders.
      if(suite.preserveCaseOrder===true)return cases[0];
      const choices=cases.map(c=>({id:c.id,goal:safeTitle(c.title)}));
      const action=await decide('suite',choices.map(c=>`case:${c.id}`),{pending:choices});
      return cases.find(c=>`case:${c.id}`===action);
    },
    async begin(testCase,{requirements=[],steps=[],startup}){
      memory?.begin(testCase.id);
      current={id:testCase.id,goal:safeTitle(testCase.title),business:business?.begin(testCase),requirements:requirements.slice(0,10),
        remaining:steps.map(code).filter(Boolean),completed:[],evidence:{},paused:false,revision:0};
      coverage?.begin(current);
      if(proactive)await decide('start',[startup?'prepare-session':'resume-session'],{task:current,
        startupTools:startup?['check-login','password-login','verify-login','select-student']:undefined});
      current.startupAuthorized=!!startup;
    },
    async path(origin,steps){
      const action=await decide('path',['reuse-path','fresh-script'],{task:current,origin,steps:steps.map(code)});
      return action==='reuse-path';
    },
    async reviewEvidence({actions,evidence,references,image,monitor,screen}){
      const allowed=actions.filter(action=>['scan-full-list','dismiss-notice','read-again','scroll-down','scroll-up','scroll-left','scroll-right'].includes(action));
      const report=await business?.report?.();
      const events=report?.evidence?.filter(e=>e.correlated).slice(-8);
      return decide('assertion-review',[...allowed,...classifications.map(c=>`classify:${c}`)],
        {task:current,evidence,references,events,monitor,screen},image);
    },
    // The JS stack has unwound here. Use the same reversible device menu as
    // interactive planning, but never replay the business tool or invent a pass.
    async incident({failure,monitor,inspect,inspectStable,operate,screen,review}){
      const history=[],seen=new Set();
      let frame=await inspect();
      const report=await business?.report?.();
      for(let i=0;frame && !frame.summary.loading && i<12;i++){
        const actions=[...frame.actions,'observe',...classifications.map(c=>`classify:${c}`)];
        const action=await decide('incident',actions,{task:current,failure,monitor,review,history,
          evidence:report?.evidence?.filter(e=>e.correlated).slice(-8),screen:frame.summary},frame.image);
        if(action.startsWith('classify:'))return action.slice(9);
        const key=digest([frame.signature,action]);
        if(seen.has(key))break;
        seen.add(key);
        const command=visualCommand(action);
        if(command?.op==='crop'){frame=await inspect([command.x,command.y,command.w,command.h]);continue;}
        if(action==='observe'){frame=await inspect();continue;}
        const previous=frame;
        const moved=await operate(action,previous.signature);
        pending.at(-1).outcome=moved?'performed':'stale';
        frame=moved?await inspectStable({previous,allowSame:true,visual:true}):await inspect();
        history.push({action,outcome:pending.at(-1).outcome});
        memory?.attempt(previous.summary,action,pending.at(-1).outcome,frame?.summary?.state);
        if(frame && moved)coverage?.transition({before:previous.summary.state,after:frame.summary.state,
          action,changed:previous.summary.state!==frame.summary.state});
      }
      return this.analyze({failure,monitor,screen:frame??screen,review});
    },
    async analyze({failure,screen,monitor,review}){
      if(!business||!current)return;
      const report=await business.report();

      return decide('diagnosis',classifications,{task:current,failure,monitor,review,screen:screen?.summary,correlations:report.correlations,evidence:report.evidence.filter(e=>e.correlated).slice(-8)},screen?.image);
    },
    async recover({inspect,inspectStable,operate,check,target,step}){
      if(!current)return;
      const name=/^(微信支付|支付宝支付|去选课|去结算)$/.test(target?.text)?target.text:undefined;
      const visited=new Map();
      let frame=await inspect(),last;
      while(frame?.image){
        const actions=[...frame.actions,'observe','recheck'];
        const action=await decide('plan',actions,{task:{...current,next:code(step),target:name,
          intent:'Restore missing control by reversible navigation. Use recheck when ready. Never submit.'},screen:frame.summary,last},frame.image);
        const command=visualCommand(action);
        const key=digest([frame.signature,command?.op??action]);
        if((visited.get(key)??0)>=2)return;
        visited.set(key,(visited.get(key)??0)+1);
        if(command?.op==='crop'){
          frame=await inspect([command.x,command.y,command.w,command.h]);continue;
        }
        if(!['observe','recheck'].includes(action)){
          last=await operate(action,frame.signature)?'performed':'stale';
          memory?.attempt(frame.summary,action,last);
          pending.at(-1).outcome=last;
          if(last==='performed' && inspectStable){
            frame=await inspectStable({previous:frame,allowSame:true});
            if(!frame)return;
          }
        }
        const verified=await check();
        if(verified?.ok)return verified;
        if(action==='recheck')return;
        frame=await inspect();
      }
    },
    async before(step,{inspect,inspectStable,operate,autoObserve=false,ledger=()=>({}),pause=fn=>fn()}={}){
      business?.step(step.action);
      const name=code(step.action);if(!current || !name)throw blocked('缺少可执行脚本工具');
      // Yield only between atomic tools. The current closure and completed
      // writes remain intact even when the agent changes its navigation plan.
      memory?.tool(name,false);
      const visits=new Map();let screen,last;
      const tools=(step.ready??[name]).map(id=>`script:${id}`);
      return pause(async()=>{
        if((autoObserve || coverage && !step.noExplore) && inspect && !step.barrier)screen=await inspect();
        if(coverage && screen && !current.paused && !Object.keys(ledger()).length && !step.noExplore){
          let selected;
          screen=await coverage.explore(screen,{inspect,inspectStable,operate,step:name,ledger:ledger(),ready:tools,
            expected:code(step.expect),options:step.options,onSelect:action=>{selected=action.slice(7);}});
          if(selected){memory?.tool(selected,false);return selected;}
        }
        const route=[];
        for(;;){
          const task={...current,next:name,expected:code(step.expect),options:step.options,barrier:!!step.barrier,
            writes:ledger(),remaining:step.remaining??current.remaining};
          const actions=current.paused?['resume','replan']:[...tools,'pause','replan'];
          if(inspect && !step.barrier)actions.push('observe');
          if(screen && operate && !step.barrier)actions.push(...screen.actions);
          const chosen=await decide('plan',actions,{task,screen:screen?.summary,last,route:route.slice(-10)},screen?.image);
          if(tools.includes(chosen)){memory?.tool(chosen.slice(7),step.barrier);return chosen.slice(7);}
          const command=visualCommand(chosen);
          const key=digest([name,screen?.signature,current.paused,command?.op??chosen]);
          visits.set(key,(visits.get(key)??0)+1);
          if(visits.get(key)>=3)throw blocked('同一阶段重复决策且无页面进展，已停止');
          if(chosen==='pause'){current.paused=true;continue;}
          if(chosen==='resume'){current.paused=false;continue;}
          if(chosen==='replan'){
            current.revision++;current.paused=false;
            screen=inspect && !step.barrier?await inspect():undefined;
            last='replanned';continue;
          }
          if(chosen==='observe'){screen=await inspect();continue;}
          if(command?.op==='crop'){
            screen=await inspect([command.x,command.y,command.w,command.h]);last='crop';continue;
          }
          const source=screen.summary;
          const prior=screen.summary?.page??screen.signature;
          last=await operate(chosen,screen.signature)?'performed':'stale';
          screen=last==='performed' && inspectStable?await inspectStable({previous:screen,allowSame:true,visual:true}):await inspect();
          if(!screen && last==='performed')throw Object.assign(Error('操作后页面未稳定'),{code:'UI_UNSTABLE'});
          pending.at(-1).outcome=last;
          const destination=screen?.summary?.page??screen?.signature;
          if(destination && last==='performed'){
            if(!route.length)route.push(prior);
            const index=route.indexOf(destination);
            if(index>=0)route.splice(index+1);else route.push(destination);
            if(destination===prior)last='same-page';
          }
          memory?.attempt(source,chosen,last,destination);
        }
      });
    },
    complete(action,evidence){
      if(evidence && /^[a-z-]{2,48}$/.test(evidence))current.evidence[action]=evidence;
      coverage?.observe(action,evidence);
      memory?.complete(action);
      current.completed.push(action);
      current.remaining=current.remaining.filter(a=>a!==action);
    },
    end(id,status){memory?.end(id,status,current?.evidence);history.push({id,status,completed:current?.completed.slice(-10)??[]});current=undefined;},
    take(){return pending.splice(0);},
    async close(){if(!closed){closed=true;await session?.close();}}
  };
}

// Domain scripts register capabilities, not executable strings. Once a tool
// returns, its private closure keeps all live objects for subsequent tools.
export async function runTools(steps,{beforeTool,afterTool,input}) {
  if(!steps.length || new Set(steps.map(s=>s.action)).size!==steps.length ||
    steps.some(s=>!code(s.action) || typeof s.run!=='function'))throw blocked('脚本工具缺失或重复');
  const pending=new Map(steps.map((step,i)=>[step.action,{...step,
    requires:step.requires??(i?[steps[i-1].action]:[])}]));
  for(const step of pending.values())if(!Array.isArray(step.requires)||step.requires.some(id=>!pending.has(id)))
    throw blocked('脚本工具引用了不存在的前置步骤');
  // Check the graph before the first write, including cycles in late stages.
  const resolved=new Set();
  while(resolved.size<pending.size){
    const next=[...pending.values()].find(s=>!resolved.has(s.action)&&s.requires.every(k=>resolved.has(k)));
    if(!next)throw blocked('脚本工具存在循环依赖');
    resolved.add(next.action);
  }
  while(pending.size){
    const ready=[...pending.values()].filter(s=>s.requires.every(k=>!pending.has(k)));
    // Each possible choice can unlock a different successor. Only expose
    // declared script metadata, not run functions or test parameters.
    const describe=s=>s && ({action:s.action,expect:code(s.expect),instruction:s.instruction,barrier:!!s.barrier});
    const options=ready.map(s=>{
      const next=[...pending.values()].find(other=>other!==s && other.requires.every(k=>k===s.action || !pending.has(k)));
      return {...describe(s),following:describe(next)};
    });
    const chosen=await beforeTool({...ready[0],ready:ready.map(s=>s.action),options,remaining:[...pending.keys()],
      barrier:ready.some(s=>s.barrier)});
    const step=ready.find(s=>s.action===chosen);
    if(!step)throw blocked('未满足当前步骤的前置条件');
    const result=await step.run(input);
    afterTool(step.action,step.summarize?.(result));
    pending.delete(step.action);
  }
}

// Legacy run(app, fixture) cases keep their JS call stack, including local
// variables and try/finally. Only awaited public page methods yield control.
export function interruptibleApp(app,{beforeTool,afterTool}) {
  const wrappers=new WeakMap();
  function wrap(object,prefix=''){
    if(!object || typeof object!=='object' || Object.getPrototypeOf(object)!==Object.prototype)return object;
    if(wrappers.has(object))return wrappers.get(object);
    const proxy=new Proxy(object,{get(target,key){
      const value=Reflect.get(target,key);
      if(typeof key!=='string')return value;
      const action=prefix+key;
      if(typeof value!=='function')return wrap(value,action+'.');
      if(value.constructor.name!=='AsyncFunction' && !value.isPageTool)return value;
      return async(...args)=>{
        const barrier=/submit|photo|camera|video|handoff|launchUnpaid|verifyNew|withOrder|login/i.test(action);
        await beforeTool({action,expect:'original-page-check',barrier});
        const result=await value.apply(target,args);
        afterTool(action);
        return result;
      };
    }});
    wrappers.set(object,proxy);
    return proxy;
  }
  return wrap(app);
}
