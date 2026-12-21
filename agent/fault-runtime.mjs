import {setTimeout as delay} from 'node:timers/promises';
import { discoverEntries } from './exploration.mjs';
import { actionPolicy } from './action-policy.mjs';
import { canResume } from './execution-context.mjs';
import { observePage } from './page-observer.mjs';
import { AsyncLocalStorage } from 'node:async_hooks';
import { digest } from './device.mjs';

// Preserve the failed read in its caller's stack. Never restart a case or replay a
// preceding click. The command fence also applies to nested page-object calls.
const skipCodes=new Set(['WRITE_FENCED','RESTORE_FAILED','IOS_OPTIONAL_ABSENT','IOS_TEST_BLOCKED','IOS_CODEX_BLOCKED','IOS_PAYMENT_HANDOFF','HW_TOPIC_UNRECOGNIZED','TRACE_MISS']);
const readable=(method,path)=>method==='GET' || method==='POST' && ['/elements','/element'].includes(path);
const retryable=error=>error instanceof Error && !skipCodes.has(error.code) &&
  !['TypeError','SyntaxError','ReferenceError','RangeError','AbortError','TimeoutError'].includes(error.name) &&
  (!error.webdriverError || ['no such element','stale element reference','no such window'].includes(error.webdriverError));

export function faultRuntime({request,readRequest=request,mobile,nativeRequest,recovery,enabled=()=>true,context=()=>({}),once,resolveWrite,onException,onEvidence=async()=>{},onReview=()=>{}}) {
  const scope=new AsyncLocalStorage();
  let reads=0,writes=0,latestTree;
  const command=(fn,canRead)=>(...args)=>{
    if (canRead(...args)) reads++;
    else {
      if(scope.getStore()?.verifying) {
        // Switching the driver context is needed to inspect a different WebView.
        if(fn===request && args[0]==='POST' && args[1]==='/context')return fn(...args);
        scope.getStore().blocked=true;
        throw Error('复核期间禁止重复设备写入');
      }
      if (playback) {
        if(playback.done)throw playback.finished;
        const [method,path]=args;
        if(fn===request && method==='POST' && path==='/context')return fn(...args);
        if(fn===request && method==='POST' && /^\/element\/[^/]+\/click$/.test(path)) {
          const element=path.slice(0,-6);
          return (async()=>{
            const text=await request('GET',`${element}/attribute/label`) || await request('GET',`${element}/text`);
            if(!actionPolicy({label:text}).allowed || !/^(我的|订单|我的订单|待支付|待付款|返回|学习|全部课程|选课|购物车|选课单|关闭|知道了|后退|查看.*|浏览.*|进入.*|打开.*)$/.test(text))throw Error('分支前置操作不属于安全导航');
            writes++;
            return fn(...args);
          })();
        }
        throw Error('分支前置命令无法安全复用，停止执行');
      }
      if(!(fn===request && args[0]==='POST' && args[1]==='/context'))writes++;
    }
    if(args[0]==='GET' && args[1]==='/source' || fn===nativeRequest && args[0]==='/source' && !args[1]){
      const revision=reads;
      return Promise.resolve(fn(...args)).then(tree=>{
        if(typeof tree==='string' && tree.includes('<XCUIElementType'))latestTree={revision,tree};
        return tree;
      });
    }
    return fn(...args);
  };
  // Re-read only a predicate. A read-only probe cannot replay its enclosing
  // tool, dismiss a dialog or issue a second business command.
  const confirmed=new WeakSet();
  const pendingProbes=new WeakMap();
  const send=command(request,readable);
  send.checkTwice=()=>!playback && !scope.getStore()?.verifying && enabled() && canResume(context());
  send.confirmPage=async probe=>{
    await delay(300);
    if(!enabled())throw Object.assign(Error('设备状态变化，停止复查'),{code:'RESTORE_FAILED'});
    return scope.run({verifying:true,blocked:false},async()=>{
      const result=await probe();
      if(scope.getStore().blocked)throw Object.assign(Error('复查期间禁止写入'),{code:'WRITE_FENCED'});
      return result;
    });
  };
  send.reviewResult=onReview;
  send.confirmedFailure=error=>{if(error instanceof Error)confirmed.add(error);return error;};
  const readMobile=command(mobile,name=>['activeAppInfo','getContexts'].includes(name));
  send.observe=observePage;
  send.searchable=()=>enabled() && !playback && canResume(context()) && Boolean(recovery()?.search);
  send.once=(key,operation,options)=>{
    if(playback || scope.getStore()?.verifying)throw Object.assign(Error('只读复核或分支回放禁止业务写入'),{code:'WRITE_FENCED'});
    return once?once(key,operation,options):operation();
  };
  const live=()=>!playback && !scope.getStore()?.verifying && enabled();
  if(resolveWrite)send.resolveWrite=(...args)=>{
    if(!live())throw Object.assign(Error('复核期间不得改变写入记录'),{code:'WRITE_FENCED'});
    return resolveWrite(...args);
  };
  send.feedback=async options=>{
    if(!live() || !canResume(context()))return false;
    await onEvidence('业务提示处理前');
    return recovery()?.feedback?.resolve(options)??false;
  };
  send.feedbackPassed=async operation=>{if(live())await recovery()?.feedback?.success(operation);};
  // Only trusted, observation-only DOM queries use this transport. Arbitrary JS counts as a write.
  send.read=command(readRequest,(method,path)=>method==='POST' && path==='/execute/sync');
  // A separately selected branch follows only the trusted parent's navigation
  // prefix. Never continue into its payment, submission or other business writes.
  let playback;
  async function runBranch(entry,runPrefix) {
    if(playback || !recovery()?.applyLearned)throw Error('分支回放环境不可用');
    const finished=Error('分支已完成');
    playback={entry,finished,done:false};
    try {
      try {await runPrefix();} catch(error) {if(error!==finished)throw error;}
      if(!playback.done)throw Object.assign(Error('未到达新分支的起始页面或验证条件已变化'),{code:'IOS_OPTIONAL_ABSENT'});
      return playback.baseline;
    } finally {playback=undefined;}
  }
  async function run(label,execute,probe,method=false,identity=probe,target) {
    const current=recovery();
    if (scope.getStore()?.verifying && !method) {
      const result=await probe();
      if(result?.status==='MATCHED')return result.value;
      if(!result || ['MISMATCHED','UNKNOWN'].includes(result.status))throw Error('嵌套读取仍未满足条件');
      return result;
    }
    if (!enabled() || !current?.fault || scope.getStore()?.verifying) {
      const result=await execute();
      return result?.status==='MATCHED'?result.value:result;
    }
    const startWrites=writes,startReads=reads;
    const site=context().stepId??scope.getStore()?.method;
    const legacy=digest([label,identity.toString()]);
    const stable=digest([site??'wait',identity.toString(),...(target?[target]:[])]);
    const base=playback?.entry.anchor===legacy || current.hasPatch?.(legacy)?legacy:stable;
    const safe=()=>enabled() && writes===startWrites && canResume(context());
    const optionsFor=route=>{
      const signature=route?(route.anchor??digest([route.pageId,route.button,route.destination])):base;
      const check=destinationOnly=>scope.run({verifying:true,blocked:false},async()=>{
        const before=reads;
        const observed=route?await route.verify():destinationOnly===true && target?.navigation?
          await probe({destinationOnly:true}):await probe();
        if(['MISMATCHED','UNKNOWN'].includes(observed?.status))return {ok:false};
        const matched=observed?.status==='MATCHED';
        const value=matched?observed.value:observed;
        const passed=route?value===true:matched || (method?value!==false:Boolean(value));
        return {ok:!scope.getStore().blocked && reads>before && passed,value:route?route.value:value};
      });
      return {signature,label,check,method,route,target};
    };
    let tried=false,applied=false,searched=false;
    const dismissed=new Set();
    let sampleAt=Date.now()+2500,previousScreen;
    // Only observe a wait which is still failing. Two equal, non-loading
    // screens identify an unexpected stop without registering the page.
    async function onMiss(round) {
      if(reads===startReads || !safe())return;
      if(round?.round===1)await onEvidence('首次检查未通过');
      if(round?.allowDialog && !playback && current.interaction && await current.interaction(latestTree?.revision>startReads?latestTree.tree:undefined,dismissed)){
        searched=false;
        return {interaction:true};
      }
      if(target && (!searched || round) && send.searchable()) {
        searched=true;
        const found=await current.search({...optionsFor(),round:round?.round});
        if(found.result?.ok)return found.result;
        if(!safe())throw Object.assign(Error(found.trace.status),{code:'RESTORE_FAILED'});
      }
      if(round)return;
      if(!tried){
        const saved=await learned(optionsFor());
        if(saved?.ok)return saved;
      }
      if(playback || !current.sample || Date.now()<sampleAt)return;
      const screen=await current.sample();
      sampleAt=Date.now()+1200;
      if(screen?.obstruction || screen && screen===previousScreen)throw Object.assign(Error(label),{code:'UI_STALLED'});
      previousScreen=screen;
    }
    async function learned(options) {
      if (!safe() || !current.applyLearned)return;
      const branch=playback?.entry;
      const selected=branch?.anchor===options.signature;
      if(!selected && !current.hasPatch(options.signature))return;
      tried=true;
      applied=true;
      const result=await current.applyLearned({...options,branch:selected?branch:undefined});
      applied=!!result;
      if(selected) {
        if(!result?.ok)throw Error('分支起始页面与记录不一致');
        playback.baseline=options.route?.value;
        playback.done=true;
        throw playback.finished;
      }
      return result;
    }
    try {
      if (method && playback?.entry.anchor===base)await learned(optionsFor());
      let result=await execute(method?undefined:onMiss);
      if(!playback && current.discoverOnSuccess===false)return result?.status==='MATCHED'?result.value:result;
      if(result?.status!=='MATCHED'){
        if(method || !safe() || !current.terms?.length || !site || reads===startReads)return result;
        const observation=latestTree?.revision>startReads?{tree:latestTree.tree}:await current.webObservation?.(site);
        if(!observation)return result;
        result={...observation,status:'MATCHED',value:result,pageId:site,state:'observed'};
      }
      if(!safe() || reads===startReads)return result.value;
      if(playback?.entry.expect?.type==='destination' && result.resetAfterRead && result.state==='list')
        throw Object.assign(Error('空态导航的前置条件不满足，已跳过'),{code:'IOS_OPTIONAL_ABSENT'});
      if(!playback && current.planCoverage && result.resetAfterRead){
        await current.planCoverage(site,result.state);
        return result.value;
      }
      const candidates=result.route?[result.route]:discoverEntries({...result,terms:current.terms,mobile:readMobile,
        read:()=>send('GET','/source',null,8000)});
      const matches=candidates.filter(r=>!target?.text || r.button!==target.text).map(route=>({route,existing:current.findBranch?.(route)}));
      const selected=playback?matches.find(m=>(m.existing?.anchor??m.route.anchor)===playback.entry.anchor):
        current.choose?.(matches,result)??(result.route?matches[0]:undefined);
      if(!selected)return result.value;
      const {existing}=selected;
      const route={...selected.route,pageId:result.pageId,value:result.value};
      if(existing)route.anchor=existing.anchor;
      try {route.verify=await route.prepare();}
      catch {if(playback)throw Error('无法读取分支前置状态');return result.value;}
      const options=optionsFor(route);
      if(playback?.entry.discovery){
        const verified=await current.explore(options);
        if(!verified?.ok)throw Object.assign(Error('未确认候选入口的目标，保留原执行结果'),{code:'IOS_OPTIONAL_ABSENT'});
        playback.done=true;
        throw playback.finished;
      }
      if(playback)await learned(options);
      else {
        try {await current.explore?.({...options,existing});}
        catch(error) {
          if(error.code==='RESTORE_FAILED')throw error;
          console.warn('[可选导航] 未完成验证，保留已确认的页面数据，交回原脚本恢复');
        }
      }
      return result.value;
    } catch(error) {
      if(!method && error && typeof error==='object' && !playback){
        pendingProbes.set(error,async()=>Boolean((await optionsFor().check()).ok));
      }
      // Only registered predicates may retry assertions, never an enclosing business tool.
      if(method && ['ERR_ASSERTION','EVIDENCE_INCOMPLETE'].includes(error?.code))throw error;
      if(error===playback?.finished || method && confirmed.has(error) || applied || current.handled(error) || !retryable(error) || !safe() || reads===startReads)throw error;
      const options=optionsFor();
      // Recheck only pure reads. A completed action is never invoked again.
      if(!confirmed.has(error)){
        await onEvidence('原步骤复查前');
        if(!playback && current.interaction && await current.interaction(latestTree?.revision>startReads?latestTree.tree:undefined,dismissed)){
          const first=await options.check().catch(()=>({ok:false}));
          if(first.ok)return first.value;
        }
        await delay(300);
        const second=await options.check().catch(()=>({ok:false}));
        onReview(!!second.ok);
        if(second.ok)return second.value;
        confirmed.add(error);
      }
      options.confirmed=confirmed.has(error);
      const saved=tried?undefined:await learned(options);
      if(saved?.ok)return saved.value;
      if(playback)throw error;
      const result=await (onException?onException(error,options):current.fault(error,options));
      if(result?.ok)return result.value;
      throw error;
    }
  }
  send.attempt=(label,execute,probe,target)=>run(label,execute,probe,false,probe,target);
  const wrapped=new WeakMap();
  function instrument(object,prefix='') {
    if(!object || typeof object!=='object' || Object.getPrototypeOf(object)!==Object.prototype)return object;
    if(wrapped.has(object))return wrapped.get(object);
    const proxy=new Proxy(object,{get(target,key){
      const value=Reflect.get(target,key);
      if(typeof key!=='string')return value;
      if(typeof value!=='function')return instrument(value,`${prefix}${key}.`);
      if(value.constructor.name!=='AsyncFunction')return value;
      const tool=(...args)=>{
        const invoke=()=>value.apply(target,args);
        const method=`${prefix}${key}`;
        const parent=scope.getStore();
        if(parent?.verifying)return invoke();
        return scope.run({method},()=>run(method,invoke,invoke,true,value));
      };
      tool.isPageTool=true;
      return tool;
    }});
    wrapped.set(object,proxy);return proxy;
  }
  return {request:send,instrument,runBranch,readProbe:error=>pendingProbes.get(error),
    mobile:readMobile,
    nativeRequest:nativeRequest && command(nativeRequest,(route,body)=>!body && route==='/source')};
}
