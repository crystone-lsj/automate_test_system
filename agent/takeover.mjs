import { exceptionHandler } from './exception.mjs';
import { digest, recoveryGoal } from './device.mjs';
import { traceStore } from '../replay/trace-store.mjs';
import { decisionProvider, sdkSession } from './provider.mjs';

const limit = { decisions:5, attempts:2, ms:30000 };
const operations = new Set(['open-learning','open-courses','open-profile','dismiss-intro','dismiss-later','next-intro','scroll-down']);
const valid = path => Array.isArray(path) && path.length>0 && path.length<=limit.decisions && path.every(step =>
  step && /^[a-f0-9]{24}$/.test(step.before) && /^[a-f0-9]{24}$/.test(step.after) && operations.has(step.action));
const term = reason => Object.assign(Error(reason),{safe:true});

// A takeover runs within the original awaited checkpoint. The model may operate the borrowed device,
// but only the original script's passed() callback can certify and persist a recovery.
export function createTakeover({id,caseRepo,config,observe,lease,info=()=>({}),remaining,clock=Date.now,
  sdkDevice,uncertain=()=>false,connect=sdkSession,pause=run=>run(),provider=decisionProvider,log=console.log,canUseModel=()=>true}) {
  const report={provider:config.mode??'responses',attempts:0,calls:0,tokens:0,unknownUsage:0,restored:0,replays:0,records:[]};
  const sdkMode=['sdk','auto'].includes(config.mode);
  const sdkMs=Math.min(180000,Math.max(5000,Number(config.sdkMs)||90000));
  const denied=new Set();
  let saving=Promise.resolve();
  let offline=false;
  async function runDevice({goal,scroll,record,check,note,steps}) {
    const end=clock()+sdkMs;
    const budget=()=>end-clock();
    const host=sdkDevice({goal,budget,record,scroll,contextInfo:info()});
    let sdk;
    try {
      if (steps && await host.replay(steps)) {
        report.replays++;
        log(`[智能接管] ${id} 已回放 MCP 操作片段`);
        return {replay:true};
      }
      if (host.changed()) throw term('回放后页面不符，停止操作并交还原脚本');
      if (!sdkMode) return;
      if (offline || !config.key || !canUseModel()) throw term('当前只允许本地恢复，未发起模型请求');
      if (report.attempts>=limit.attempts) throw term('已达到每条用例两次接管上限');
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
        if (record.calls) report.unknownUsage++;
        if (host.changed() || config.mode!=='auto' || !canUseModel()) {
          offline=true;
          throw term(host.changed()?'SDK 操作后中断，禁止补点，交还原脚本':'SDK 超时或连接失败，本条用例停止联网');
        }
        note('SDK 未执行设备操作，重新观察后尝试 Responses');
        return;
      }
      if (Number.isSafeInteger(turn.tokens) && turn.tokens>=0) {report.tokens+=turn.tokens;record.tokens+=turn.tokens;}
      else report.unknownUsage++;
      record.probe=turn.verified;
      if (!record.actions.length) throw term('SDK 未执行设备动作，继续原脚本检查');
      return {replay:false,path:host.steps()};
    } finally {
      host.device.close();
      record.tools=host.device.events;
      try {await sdk?.close();} finally {await host.restore();}
    }
  }

  function checkpoint(label, options={}) {
    const goal=recoveryGoal(label,options.goal);
    const stepId=digest([id,goal,label]);
    const storage=traceStore(caseRepo,'ios',`${id}-${stepId}`);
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
            const compatible=saved?.caseId===id && saved.stepId===stepId;
            let replay = compatible && saved.version===1 && valid(saved.steps) && saved.steps[0].before===state.signature;
            const generic=compatible && saved.version===2 && saved.goal===goal;
            if (['protected','loading'].includes(state.summary.kind)) throw term('受保护页面或加载中，不执行接管');
            if (sdkDevice && sdkMode && !replay && !generic && !state.summary.actions.length && state.summary.kind==='navigation' && goal==='clear-overlay') throw term('遮挡已消失，交还原脚本核对');
            if (sdkDevice && !replay && (generic || sdkMode)) {
              const borrowedAt=clock();
              const result=await pause(()=>runDevice({goal,scroll:!!options.scroll,record,check,note,steps:generic?saved.steps:undefined}));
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
                decisions++;report.calls++;record.calls++;
                let result;
                try {result=await Promise.race([client.decide({summary,signal,image}),aborted]);}
                catch(error) {offline=true;report.unknownUsage++;throw term(signal.aborted?'模型决策超时':'模型服务或工具调用失败，本条用例停止联网');}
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
        if (!path.length || replay) return;
        saving=saving.then(async()=>{
          record.script=await storage.write('agent',{version,caseId:id,stepId,goal,steps:path});
          log(`[智能接管] 已保存恢复片段 ${record.script}`);
        }).catch(()=>{record.reason='无法保存恢复片段';});
      },
    };
  }
  // Diagnostic proposals share the case budget. They have no connection to device execution.
  async function diagnose(item,summary,layout) {
    if (offline || !config.key || !canUseModel() || report.attempts>=limit.attempts) {
      item.skip=report.attempts>=limit.attempts?'接管次数已用尽':'离线、未配置密钥或模型不可用';return;
    }
    log(`[异常诊断] ${id} · ${item.reason} · 只读分析，不执行设备操作`);
    const client=provider({...config,mode:sdkMode?'sdk':'responses'});
    report.attempts++;report.calls++;item.calls++;
    const signal=AbortSignal.timeout(Math.floor(sdkMode?sdkMs:limit.ms));
    try {
      const result=await client.decide({summary,signal,diagnosis:true,image:config.image && layout ? layout() : undefined});
      if (Number.isSafeInteger(result.tokens) && result.tokens>=0) {item.tokens=result.tokens;report.tokens+=result.tokens;}
      else report.unknownUsage++;
      if (summary.actions.includes(result.action)) {
        item.source=sdkMode?'sdk':'responses';item.suggestion=result.action;
      } else item.skip='模型未能确定原因';
    } catch {
      offline=true;report.unknownUsage++;item.skip='模型诊断超时或不可用，保留原始失败';
    } finally {await client.close().catch(()=>{});}
  }
  const exception=exceptionHandler({report,lease,observe,info,clock,pause,checkpoint,diagnose,uncertain,log});
  return {checkpoint,exception,async finish(){
    await saving;
    for (const record of report.records) if (record.status==='awaiting-assertion') record.status='unverified';
    return report;
  }};
}
