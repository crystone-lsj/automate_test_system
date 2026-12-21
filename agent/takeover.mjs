import { aiScheduler } from './ai-scheduler.mjs';
import { faultIdentity } from './execution-context.mjs';
import { exceptionHandler } from './exception.mjs';
import { digest, recoveryGoal } from './device.mjs';
import { traceStore } from '../replay/trace-store.mjs';
import { decisionProvider, sdkSession } from './provider.mjs';
import { actionPolicy } from './action-policy.mjs';

// Only a script-declared reversible navigation with an independent destination
// check may turn a failed locator into an agent click. Never infer it from prose.
function navigationGoal(target){
  if(!['native','web'].includes(target?.surface) || !target.navigation)return;
  const {text,navigation:{area,title,destination}}=target;
  if(![text,area,title,destination].every(value=>typeof value==='string' &&
    /^[\p{Script=Han}A-Za-z0-9 ·「」]{1,40}$/u.test(value) && !/\d{5}/.test(value)))return;
  if(!actionPolicy({label:text}).allowed)return;
  return {surface:target.surface,text,area,title,destination};
}

const limit = { decisions:5, attempts:2, ms:30000 };
const operations = new Set(['open-learning','open-courses','open-profile','dismiss-intro','dismiss-later','next-intro','scroll-down']);
const valid = path => Array.isArray(path) && path.length>0 && path.length<=limit.decisions && path.every(step =>
  step && /^[a-f0-9]{24}$/.test(step.before) && /^[a-f0-9]{24}$/.test(step.after) && operations.has(step.action));
const term = reason => Object.assign(Error(reason),{safe:true});

// A takeover runs within the original awaited checkpoint. The model may operate the borrowed device,
// but only the original script's passed() callback can certify and persist a recovery.
export function createTakeover({id,caseRepo,config,observe,lease,info=()=>({}),remaining,clock=Date.now,
  suite='ios',learning,knowledge,visualFallback,diagnose:plannerDiagnosis,scheduler=aiScheduler(),failedFaults=new Set(),sdkDevice,uncertain=()=>false,connect=sdkSession,pause=run=>run(),provider=decisionProvider,log=console.log,canUseModel=()=>true}) {
  const report={provider:config.mode??'responses',attempts:0,calls:0,tokens:0,unknownUsage:0,restored:0,replays:0,records:[]};
  function charge(turn){
    scheduler.charge(turn.tokens);
    if(Number.isSafeInteger(turn.inputTokens) && Number.isSafeInteger(turn.outputTokens)){
      report.inputTokens=(report.inputTokens??0)+turn.inputTokens;
      report.outputTokens=(report.outputTokens??0)+turn.outputTokens;
    }else report.unsplit=(report.unsplit??0)+1;
  }
  const admit=(key)=>{
    const skip=scheduler.admit(key);
    if(skip)throw term(skip);
  };
  const sdkMode=['sdk','auto'].includes(config.mode);
  const sdkMs=Math.min(180000,Math.max(5000,Number(config.sdkMs)||90000));
  if(learning)report.learning=learning.changes;
  const denied=new Set();
  let saving=Promise.resolve();
  let offline=false;
  async function runDevice({goal,scroll,record,check,note,steps,faultLabel,route,anchor,method,navigation}) {
    const end=clock()+sdkMs;
    const budget=()=>end-clock();
    const discovered=[];
    const contextInfo=info();
    if(contextInfo.monitor)record.monitor=contextInfo.monitor;
    const host=sdkDevice({goal,budget,record,scroll,contextInfo,faultLabel,route,
      terms:learning?.terms,onBranch:(path,expect)=>discovered.push({path,expect}),
      verifyAction:faultLabel?check:undefined});
    let sdk;
    try {
      if (steps && await host.replay(steps)) {
        if(!host.changed())throw term('没有可验证的设备操作');
        report.replays++;
        log(`[智能接管] ${id} 已回放 MCP 操作片段`);
        return {replay:true,path:host.steps()};
      }
      if (host.changed()) throw term('回放后页面不符，停止操作并交还原脚本');
      if(record.shared && steps){record.shared=false;record.stale=true;}
      if (!sdkMode) return;
      if (offline || !config.key || !canUseModel()) throw term('当前只允许本地恢复，未发起模型请求');
      if(config.direct && !route){
        const trace=await config.direct.run('fault',{owned:true,probe:method?undefined:check,detail:{
          navigation,
          target:typeof faultLabel==='string' && /^[\p{Script=Han}「」 ，、]{1,64}$/u.test(faultLabel)?faultLabel:goal,
          monitor:contextInfo.monitor,requirements:contextInfo.requirements,expected:contextInfo.expected,
        }});
        if(!trace)throw term('无法交接设备，未重发操作');
        record.actions.push(...trace.actions);
        record.direct=true;
        return {replay:false,path:[]};
      }
      if (report.attempts>=limit.attempts) throw term('已达到每条用例两次接管上限');
      admit();
      report.attempts++;
      log(`[智能接管] ${id} · ${goal} · Codex SDK 借用当前设备，原脚本已暂停`);
      let turn;
      try {
        sdk=await connect({...config,device:host.device});
        if (budget()<500) throw Error('expired');
        const signal=AbortSignal.timeout(Math.floor(budget()));
        report.calls++;record.calls++;
        turn=await sdk.run({goal:host.prompt,signal,verify:async()=>{
          await host.restore();
          return check ? Boolean(await check()) : false;
        }});
      } catch {
        if (record.calls) {report.unknownUsage++;scheduler.charge(null);}
        if (host.changed() || config.mode!=='auto' || !canUseModel()) {
          offline=true;
          throw term(host.changed()?'SDK 操作后中断，禁止补点，交还原脚本':'SDK 超时或连接失败，本条用例停止联网');
        }
        note('SDK 未执行设备操作，重新观察后尝试 Responses');
        return;
      }
      charge(turn);
      if (Number.isSafeInteger(turn.tokens) && turn.tokens>=0) {report.tokens+=turn.tokens;record.tokens+=turn.tokens;}
      else report.unknownUsage++;
      record.probe=turn.verified;
      if(!turn.verified && !uncertain() && budget()>2500 && host.continueSearch) {
        await host.continueSearch();
        record.probe=check?Boolean(await check()):false;
      }
      if (!host.changed() || !record.actions.length) throw term('SDK 未执行设备动作，继续原脚本检查');
      const path=host.steps();
      if(anchor && learning && !uncertain()) {
        const prefix=(a,b)=>a.length<=b.length && a.every((step,i)=>digest(step)===digest(b[i]));
        for(const item of discovered) {
          if(record.probe && prefix(item.path,path))continue;
          if(discovered.some(other=>other.path.length>item.path.length && prefix(item.path,other.path)))continue;
          await learning.branch(anchor,item.path,item.expect);
        }
      }
      return {replay:false,path};
    } finally {
      host.device.close();
      record.tools=host.device.events;
      record.denials=host.device.denials??[];
      try {await sdk?.close();} finally {await host.restore();}
    }
  }

  function checkpoint(label, options={}) {
    const goal=options.automatic?options.goal:recoveryGoal(label,options.goal);
    const owner=options.automatic?'fault':id;
    const stepId=digest([owner,goal,options.scope??label]);
    const storage=traceStore(caseRepo,'ios',`${owner}-${stepId}`);
    let pending,used=false;
    return {
      async recover({deadline=Infinity,check,readOnly=false}={}) {
        if (used || lease.busy() || denied.has(stepId)) return false;
        used=true;
        const start=clock();
        let borrowed=0;
        const budget=()=>{
          try {return Math.min(start+limit.ms+borrowed-clock(),deadline+borrowed-clock(),remaining(limit.ms));}
          catch {return 0;}
        };
        const record={goal,stepId,actions:[],status:'observing',calls:0,tokens:0};
        report.records.push(record);
        let client;
        const note=message=>{record.reason=message;log(`[智能接管] ${message}`);};
        const capture=async()=>{
          if (budget()<300) throw term('接管时间预算已用尽');
          return observe(goal,{scroll:!!options.scroll,readOnly,budget});
        };
        try {
          return await lease.borrow(async()=>{
            let state=await capture();
            if (readOnly || state.summary.kind==='unconfirmed') throw term('前一条命令状态不确定，已通过 WDA 只读复核，不追加点击');
            let saved;
            try {saved=await storage.read('agent');} catch {note('历史恢复片段损坏，已跳过');}
            if(!saved && options.shared){
              const steps=await knowledge.read(options.shared);
              if(steps){
                saved={version:2,caseId:owner,stepId,goal,steps};
                record.shared=true;
                log('[历史知识] 找到同一现场的安全导航，重新核验控件和业务目标');
              }
            }
            const compatible=saved?.caseId===owner && saved.stepId===stepId;
            let replay = compatible && saved.version===1 && valid(saved.steps) && saved.steps[0].before===state.signature;
            const generic=compatible && saved.version===2 && saved.goal===goal;
            if (['protected','loading'].includes(state.summary.kind)) throw term('受保护页面或加载中，不执行接管');
            if (sdkDevice && sdkMode && !replay && !generic && !state.summary.actions.length && state.summary.kind==='navigation' && goal==='clear-overlay') throw term('遮挡已消失，交还原脚本核对');
            if (sdkDevice && !replay && (generic || sdkMode)) {
              const borrowedAt=clock();
              const execute=()=>runDevice({goal,scroll:!!options.scroll,record,check,note,method:options.method,navigation:options.navigation,steps:generic?saved.steps:undefined,faultLabel:options.automatic?label:undefined,route:options.route,anchor:options.anchor});
              const result=await (options.automatic?execute():pause(execute));
              borrowed=clock()-borrowedAt;
              if (result) {
                record.status='awaiting-assertion';
                pending={record,path:result.path??[],replay:result.replay,version:2};
                return true;
              }
              state=await capture();
            }
            if (!state.summary.actions.length) throw term('现场没有唯一且安全的可执行动作');
            let last, repeats=0,decisions=0;
            const path=[];
            let changedRoute=false;
            const context=info();
            const previous=[];
            if (replay) {report.replays++; log(`[智能接管] ${id} 已命中本地恢复片段`);}
            while (record.actions.length<limit.decisions && decisions<limit.decisions) {
              if (budget()<500) throw term('接管时间预算已用尽');
              if (!state.summary.actions.length) break;
              let action,source='replay';
              const step=replay && saved.steps[record.actions.length];
              if (step && step.before===state.signature && state.summary.actions.includes(step.action)) {
                action=step.action;
              } else {
                replay=false;
                if (sdkDevice && config.mode==='sdk') throw term('旧片段不再匹配，交还原脚本，避免重复操作');
                if (offline || !config.key || !canUseModel()) throw term('当前只允许本地恢复，未发起模型请求');
                if (!client) {
                  if (report.attempts>=limit.attempts) throw term('已达到每条用例两次接管上限');
                  report.attempts++;
                  client=provider({...config,...(sdkDevice?{mode:'responses'}:{}),notice:note});
                  log(`[智能接管] ${id} · ${goal} · 第 ${report.attempts} 次，原脚本已暂停`);
                }
                const summary={caseId:id,goal,step:stepId,...context,previous:[...previous],...state.summary};
                const signal=AbortSignal.timeout(Math.max(1,Math.floor(budget())));
                const aborted=new Promise((_,reject)=>signal.addEventListener('abort',()=>reject(term('模型决策超时')),{once:true}));
                const image=config.image && state.layout ? state.layout() : undefined;
                admit();
                decisions++;report.calls++;record.calls++;
                let result;
                try {result=await Promise.race([client.decide({summary,signal,image}),aborted]);}
                catch(error) {offline=true;report.unknownUsage++;scheduler.charge(null);throw term(signal.aborted?'模型决策超时':'模型服务或工具调用失败，本条用例停止联网');}
                charge(result);
                if (Number.isSafeInteger(result.tokens) && result.tokens>=0) {report.tokens+=result.tokens;record.tokens+=result.tokens;}
                else report.unknownUsage++;
                if (result.retry) {state=await capture();continue;}
                action=result.action;source=result.provider;
                if (action==='stop') break;
                if (!operations.has(action) || !state.summary.actions.includes(action)) throw term('拒绝模型返回的未授权动作');
              }
              const fresh=await capture();
              if (fresh.signature!==state.signature || !fresh.summary.actions.includes(action)) {
                if (replay || !fresh.summary.actions.length) break;
                state=fresh; continue;
              }
              if (budget()<500) throw term('接管时间预算已用尽');
              if (!await fresh.execute(action)) throw term('目标已变化，取消执行');
              const after=await capture();
              const changed=state.signature!==after.signature;
              record.actions.push({action,source,changed});
              log(`[智能接管] ${source} · ${action} · ${changed?'页面发生变化':'页面未变化'}`);
              previous.push({page:state.summary.page,action,changed});
              if (changed) path.push({before:state.signature,action,after:after.signature});
              const key=`${state.signature}-${action}`;
              repeats=changed ? 0 : last===key ? repeats+1 : 1;last=key;
              state=after;
              if (check && await check()) break;
              if (repeats>=2) throw term('连续两次相同操作未生效，已停止');
              if (replay && step.after!==state.signature) {
                changedRoute=true;
                note('恢复片段结果发生变化，停止旧路径并重新观察');
                replay=false;
              } else if (replay && record.actions.length>=saved.steps.length) break;
            }
            if (record.actions.length) {
              record.status='awaiting-assertion';
              pending={record,path,replay:replay && !changedRoute};
              log('[智能接管] 已交还控制权，等待原步骤断言');
            } else {record.status='stopped';note('未执行动作，继续原脚本检查');}
            return record.actions.length>0;
          });
        } catch(error) {
          record.status='stopped';denied.add(stepId);
          note(error.safe ? error.message : '观察或执行失败，已停止接管并保留原检查');
          return false;
        } finally {
          record.durationMs=clock()-start;
          if (client) await client.close().catch(()=>{});
        }
      },
      passed() {
        if (!pending) return;
        const {record,path,replay,version=1}=pending;pending=undefined;
        record.status='verified';report.restored++;
        log('[智能接管] 原步骤断言通过');
        if(version===2 && path.length && options.shared && !record.shared)
          saving=saving.then(()=>knowledge.save(options.shared,'verified',path));
        if (version===2 && path.length && learning && options.anchor && !options.transient) {
          saving=saving.then(()=>options.route?
            learning.branch(options.anchor,path,{type:'destination',topic:options.route.destination,destination:digest(['destination',options.route.destination])}):
            learning.patch(options.anchor,path)).catch(()=>{record.reason='写入学习路径失败';});
        }
        if (!path.length || replay) return;
        saving=saving.then(async()=>{
          record.script=await storage.write('agent',{version,caseId:owner,stepId,goal,steps:path});
          log(`[智能接管] 已保存恢复片段 ${record.script}`);
        }).catch(()=>{record.reason='无法保存恢复片段';});
      },
    };
  }
  // Diagnostic proposals share the case budget. They have no connection to device execution.
  async function diagnose(item,summary,layout,signature) {
    if (offline || !config.key || !canUseModel() || report.attempts>=limit.attempts) {
      item.skip=report.attempts>=limit.attempts?'接管次数已用尽':'离线、未配置密钥或模型不可用';return;
    }
    const diagnosisKey=faultIdentity(info(),item.reason,signature??summary);
    const skip=scheduler.admit(diagnosisKey);
    if(skip){item.skip=skip;item.detail??=skip;return;}
    log(`[异常诊断] ${id} · ${item.reason} · 只读分析，不执行设备操作`);
    const client=provider({...config,mode:sdkMode?'sdk':'responses'});
    report.attempts++;report.calls++;item.calls++;
    const signal=AbortSignal.timeout(Math.floor(sdkMode?sdkMs:limit.ms));
    try {
      const result=await client.decide({summary,signal,diagnosis:true,image:config.image && layout ? layout() : undefined});
      charge(result);
      if (Number.isSafeInteger(result.tokens) && result.tokens>=0) {item.tokens=result.tokens;report.tokens+=result.tokens;}
      else report.unknownUsage++;
      if (summary.actions.includes(result.action)) {
        item.source=sdkMode?'sdk':'responses';item.suggestion=result.action;
      } else item.skip='模型未能确定原因';
    } catch {
      offline=true;report.unknownUsage++;scheduler.charge(null);item.skip='模型诊断超时或不可用，保留原始失败';
    } finally {await client.close().catch(()=>{});}
  }
  // Execute a declarative step at its original observation, with no network fallback.
  // A stale starting page is a miss. After the first mutation, never try another path.
  async function applyLearned({signature,label,check,route,branch}) {
    const candidates=branch?[branch]:learning?.patches(signature)??[];
    if(!candidates.length || lease.busy() || uncertain() || !sdkDevice)return;
    return pause(()=>lease.borrow(async()=>{
      const started=clock();
      for(const candidate of candidates) {
        if(candidate.anchor!==signature)continue;
        if(branch && (branch.expect.type==='destination')!==Boolean(route))continue;
        const record={goal:branch?'branch':'patch',stepId:candidate.key,actions:[],calls:0,tokens:0,status:'unverified'};
        const host=sdkDevice({goal:'fault',faultLabel:label,record,scroll:true,contextInfo:info(),route,terms:learning?.terms,
          budget:()=>started+sdkMs-clock(),verifyAction:route?async()=>Boolean((await check())?.ok):undefined});
        try {
          const matched=await host.replay(candidate.steps);
          if (!matched && !host.changed()) {
            if(branch && !uncertain())await learning?.mark?.(candidate,'INVALID');
            continue;
          }
          report.records.push(record);
          if (!matched || !host.changed() || uncertain())throw Error('学习路径发生变化，停止追加操作');
          if(!branch)await host.restore();
          const result=branch?{ok:await host.confirms(branch.expect)}:await check();
          if(!result?.ok || uncertain())throw Error('学习路径的目标复核未通过');
          await learning?.mark?.(candidate,'NAVIGATION_VERIFIED');
          record.status='verified';report.replays++;report.restored++;
          log(`[自动学习] 已离线执行${branch?'独立分支':'原用例补步'} ${candidate.key}`);
          return result;
        } catch(error) {
          if(host.changed() && !uncertain())await learning?.mark?.(candidate,'INVALID');
          if(host.changed() || branch || uncertain())throw error;
        } finally {
          record.durationMs=clock()-started;
          record.denials=host.device.denials??[];
          host.device.close();await host.restore();
        }
      }
    }));
  }
  const handled=new WeakSet();
  // Failure scopes are created on demand, after an actual exception. Only the
  // original predicate can supply the value used by the next line of the case.
  async function recoverFault(error,{signature,label,check,capture,method=false,route,target,confirmed=false}) {
    if (handled.has(error) || lease.busy() || uncertain())return;
    handled.add(error);
    const start=clock();
    const item={reason:method?'page-operation':'wait-failed',finding:'locator-miss',status:'failed',source:'local',calls:0,tokens:0};
    report.diagnostics.push(item);
    const navigation=!method && !route?navigationGoal(target):undefined;
    let destinationOnly=false;
    const probe=async()=>{
      if(uncertain())return;
      try {const result=await check(destinationOnly);return !uncertain() && result?.ok?result:undefined;}
      catch {return undefined;}
    };
    try {
      const evidence=await capture?.();
      if (/^evidence\/failure-\d+\.png$/.test(evidence?.screenshot)) item.screenshot=evidence.screenshot;
      const local=!confirmed && !route && await lease.borrow(probe);
      if(local){item.status='recovered';item.message='重新读取已满足原检查条件';return local;}
      if (uncertain())return;
      const end=clock()+10000;
      const state=await lease.borrow(()=>observe('navigation',{budget:()=>end-clock()}));
      const {kind,page,surface}=state.summary;
      item.observation={kind,page,surface};
      if (['intro','dialog'].includes(kind)) item.finding='overlay';
      if(uncertain() || ['protected','unconfirmed','loading'].includes(kind)) {
        item.message='页面受保护、加载中或前序命令状态不明，未追加操作';return;
      }
      const goal=route?'explore':surface==='web' && ['dialog','intro'].includes(kind)?'clear-overlay':sdkMode?'fault':recoveryGoal(label);
      const shared=knowledge?.key(signature,state.signature,goal);
      const key=digest([suite,signature,state.signature,...(shared?[shared]:[])]);
      const failureKey=faultIdentity(info(),error.code??item.reason,key);
      if (failedFaults.has(failureKey)) {scheduler.avoid();item.message='同一现场本轮已尝试恢复，跳过重复联网';return;}
      const before=report.records.length;
      if(target) {
        const name=navigation?navigation.area+'「'+navigation.text+'」':/^(微信支付|支付宝支付)$/.test(target.text)?target.text:'目标控件';
        label=`寻找${name}`;
        log(`[页面识别] ${surface==='web'?'H5':'原生'} · ${label}`);
      }
      const transient=!route && ['intro','dialog'].includes(kind);
      const guard=checkpoint(label,{automatic:true,scope:key,goal,scroll:!route,route,anchor:signature,shared,transient,method,navigation});
      let directResult;
      const acted=await guard.recover({check:async clicked=>{
        if(navigation && clicked===true)destinationOnly=true;
        const result=await probe();
        if(config.direct && !route && result)directResult=result;
        return Boolean(result);
      }});
      const record=report.records[before];
      if(record){
        record.observation={kind,page,surface};
        record.trigger=route?'discovery':error.code==='UI_STALLED'?'stalled':item.reason;
        item.source=record.actions[0]?.source??(record.calls?report.provider:'local');
        item.stepId=record.stepId;item.calls=record.calls;item.tokens=record.tokens;
      }
      if(route && !acted && !uncertain() && !record?.calls && !record?.actions.length && (!sdkMode || !config.key || !canUseModel())) {
        item.status='incomplete';item.message='本地证据已核实，未联网探索，不保存导航路径';
        return;
      }
      if (acted && !uncertain()) {
        const verified=(record?.direct && directResult) || await lease.borrow(probe);
        if(verified){
          guard.passed();await saving;
          // The branch assertion ends at the reusable navigation boundary. A
          // separate reversible navigation can inspect the next safe screen.
          if(route?.view && !record?.shared && record?.calls && info().stepId && sdkDevice && !uncertain()) {
            await lease.borrow(async()=>{
              const deadline=clock()+Math.min(30000,sdkMs-(record.durationMs??0));
              const host=sdkDevice({goal:'explore',budget:()=>deadline-clock(),record,route,verifiedEntry:true});
              try {await host.inspectNext?.();}
              catch {record.extension='未确认，保留已验证入口';}
              finally {host.device.close();await host.restore();}
            });
          }
          item.status='recovered';item.message=route?`已验证「${route.button}」进入${route.destination}，保留点击前结果，继续原用例`:'故障现场已恢复，原检查通过，继续当前用例';
          return verified;
        }
        item.message='设备操作后原检查仍未通过，未保存路径';
      }
      // Only a failed read and a recovery session that made no changes can
      // yield to the suite's visual planner. Its check is the original predicate.
      if(visualFallback && !method && !route && !acted && !uncertain() && record?.calls &&
         !record.actions.length && !record.tools?.some(t=>['click_element','go_back','input_text','scroll_page'].includes(t.tool)) &&
         ['UI_STALLED','UI_WAIT_TIMEOUT','UI_MISMATCH','UI_UNSTABLE','ERR_ASSERTION','OPERATION_FEEDBACK'].includes(error.code)){
        failedFaults.add(failureKey);
        const restored=await visualFallback({target,check:()=>lease.borrow(probe)});
        if(restored?.ok && !uncertain()){
          failedFaults.delete(failureKey);
          item.status='recovered';item.source='visual';item.message='主 Agent 视觉恢复后原定位复核通过';
          return restored;
        }
      }
      if(record?.calls || record?.actions.length){
        failedFaults.add(failureKey);
        await knowledge?.save(shared,record.shared?'invalid':'failed',[],failureKey);
      }
      item.message??=record?.reason??'未找到已验证的恢复路径';
    } catch {item.message='恢复过程未完成，保留原错误';}
    finally {
      item.durationMs=clock()-start;
      item.message??='无法确认设备状态，未恢复';
      log(`[${route?'可选导航':'故障接管'}] ${item.message}`);
    }
  }
  const fault=(error,options)=>pause(()=>recoverFault(error,options));
  const exception=exceptionHandler({report,lease,observe,info,clock,pause,diagnose,uncertain,log,incident:plannerDiagnosis});
  async function explore(options) {
    const index=report.diagnostics.length;
    log(`[可选导航] ${options.route.button} · ${options.existing?'复核已有路径':'检查历史路径'}`);
    if(options.existing){
      try {
        const result=await applyLearned({...options,branch:options.existing});
        if(result?.ok)return result;
      } catch {
        if(uncertain())throw Object.assign(Error('回放后设备状态不确定'),{code:'RESTORE_FAILED'});
        log('[可选导航] 旧路径操作后复核失败，等待原脚本恢复现场');return;
      }
    }
    const result=await fault({code:'OPTIONAL_NAVIGATION'},options);
    const item=report.diagnostics[index];
    if(item){item.reason='exploration';if(!result)item.status='incomplete';}
    if(uncertain())throw Object.assign(Error('探索结束后设备状态不确定'),{code:'RESTORE_FAILED'});
    return result;
  }
  return {checkpoint,fault,explore,applyLearned,handled:error=>handled.has(error),exception:async(error,options)=>{
    if(handled.has(error))return false;
    return exception(error,options);
  },async finish(){
    await saving;
    for (const record of report.records) if (record.status==='awaiting-assertion') record.status='unverified';
    report.budget=scheduler.summary();
    return report;
  }};
}
