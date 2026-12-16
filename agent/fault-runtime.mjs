import { sensitive } from './sdk-device.mjs';
import { orderTab } from '../ios-mcp-device.mjs';
import { AsyncLocalStorage } from 'node:async_hooks';
import { digest } from './device.mjs';

// Preserve the failed read in its caller's stack. Never restart a case or replay a
// preceding click. The command fence also applies to nested page-object calls.
const protectedTask=/支付返回后|订单确认|确认订单|签订|付款码|结算按钮|立即支付|微信支付|支付宝支付|取消订单|收银|退款|登录|密码|学员|授权|隐私|验证码|支付方式|支付渠道|支付入口|支付结果|支付成功|支付金额|支付前|支付按钮|确认支付|人工返回|付款返回|付款成功|订单未新增|待支付列表未新增|新增.*订单|收货|地址|协议|优惠|勾选|金额|加购|删除|提交|判题|批改|拍照|拍摄|视频|播放器|上传|购买|下单|报名|保存|认证|外部应用|checkout|submit|password|login|payment app/i;
const skipCodes=new Set(['IOS_OPTIONAL_ABSENT','IOS_TEST_BLOCKED','IOS_CODEX_BLOCKED','IOS_PAYMENT_HANDOFF','HW_TOPIC_UNRECOGNIZED','TRACE_MISS','ERR_ASSERTION']);
const readable=(method,path)=>method==='GET' || method==='POST' && ['/elements','/element'].includes(path);
const retryable=error=>error instanceof Error && !skipCodes.has(error.code) &&
  !['TypeError','SyntaxError','ReferenceError','RangeError','AbortError','TimeoutError'].includes(error.name) &&
  (!error.webdriverError || ['no such element','stale element reference','no such window'].includes(error.webdriverError));

export function faultRuntime({request,mobile,nativeRequest,recovery,enabled=()=>true,context=()=>({}),onException}) {
  const scope=new AsyncLocalStorage();
  let reads=0,writes=0;
  const command=(fn,canRead)=>(...args)=>{
    if (canRead(...args)) reads++;
    else {
      if(scope.getStore()?.verifying) {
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
            if(!text || (sensitive.test(text) && !orderTab(text)) || /加购|删除|签约|取消订单|更改/.test(text))throw Error('分支前置操作不属于安全导航');
            writes++;
            return fn(...args);
          })();
        }
        throw Error('分支前置命令无法安全复用，停止执行');
      }
      writes++;
    }
    return fn(...args);
  };
  const send=command(request,readable);
  // Only trusted, observation-only DOM queries use this transport. Arbitrary JS counts as a write.
  send.read=command(request,(method,path)=>method==='POST' && path==='/execute/sync');
  // A separately selected branch follows only the trusted parent's navigation
  // prefix. Never continue into its payment, submission or other business writes.
  let playback;
  async function runBranch(entry,runPrefix) {
    if(playback || !recovery()?.applyLearned)throw Error('分支回放环境不可用');
    const finished=Error('分支已完成');
    playback={entry,finished,done:false};
    try {
      try {await runPrefix();} catch(error) {if(error!==finished)throw error;}
      if(!playback.done)throw Error('未到达新分支的起始页面或验证条件已变化');
    } finally {playback=undefined;}
  }
  async function run(label,execute,probe,method=false,identity=probe) {
    const current=recovery();
    if (scope.getStore()?.verifying && !method) {
      const value=await probe();
      if(!value)throw Error('嵌套读取仍未满足条件');
      return value;
    }
    if (!enabled() || !current?.fault || scope.getStore()?.verifying) {
      try {return await execute();} catch(error) {
        if(error?.code==='UI_ALTERNATE_OBSERVATION' && !scope.getStore()?.verifying)return error.route.value;
        throw error;
      }
    }
    const startWrites=writes,startReads=reads;
    const base=digest([label,identity.toString()]);
    const safe=()=>{
      const {page,stage,expected}=context();
      return enabled() && writes===startWrites && !protectedTask.test([label,page,stage,expected].join(' '));
    };
    const optionsFor=route=>{
      const signature=route?digest([label,identity.toString(),route.button,route.destination]):base;
      const check=()=>scope.run({verifying:true,blocked:false},async()=>{
        const before=reads;
        const value=route?await route.verify():await probe();
        const passed=route?value===true:method?value!==false:Boolean(value);
        return {ok:!scope.getStore().blocked && reads>before && passed,value:route?route.value:value};
      });
      return {signature,label,check,method,route};
    };
    let tried=false,applied=false;
    let sampleAt=Date.now()+2500,previousScreen;
    // Only observe a wait which is still failing. Two equal, non-loading
    // screens identify an unexpected stop without registering the page.
    async function onMiss() {
      if(reads===startReads || !safe())return;
      if(!tried){
        const saved=await learned(optionsFor());
        if(saved?.ok)return saved;
      }
      if(playback || !current.sample || Date.now()<sampleAt)return;
      const screen=await current.sample();
      sampleAt=Date.now()+1200;
      if(screen && screen===previousScreen)throw Object.assign(Error(label),{code:'UI_STALLED'});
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
        playback.done=true;
        throw playback.finished;
      }
      return result;
    }
    try {
      if (method && playback?.entry.anchor===base)await learned(optionsFor());
      return await execute(method?undefined:onMiss);
    } catch(error) {
      if(error===playback?.finished || applied || current.handled(error) || !retryable(error) || !safe() || reads===startReads || protectedTask.test(error.message))throw error;
      const route=error.code==='UI_ALTERNATE_OBSERVATION'?error.route:undefined;
      const options=optionsFor(route);
      const saved=tried?undefined:await learned(options);
      if(saved?.ok)return saved.value;
      if(playback)throw error;
      const result=await (onException?onException(error,options):current.fault(error,options));
      if(result?.ok)return result.value;
      throw error;
    }
  }
  send.attempt=(label,execute,probe)=>run(label,execute,probe);
  const wrapped=new WeakMap();
  function instrument(object,prefix='') {
    if(!object || typeof object!=='object' || Object.getPrototypeOf(object)!==Object.prototype)return object;
    if(wrapped.has(object))return wrapped.get(object);
    const proxy=new Proxy(object,{get(target,key){
      const value=Reflect.get(target,key);
      if(typeof key!=='string')return value;
      if(typeof value!=='function')return instrument(value,`${prefix}${key}.`);
      if(value.constructor.name!=='AsyncFunction')return value;
      return (...args)=>{
        const invoke=()=>value.apply(target,args);
        return run(`${prefix}${key}`,invoke,invoke,true,value);
      };
    }});
    wrapped.set(object,proxy);return proxy;
  }
  return {request:send,instrument,runBranch,
    mobile:command(mobile,name=>['activeAppInfo','getContexts'].includes(name)),
    nativeRequest:nativeRequest && command(nativeRequest,(route,body)=>!body && route==='/source')};
}
