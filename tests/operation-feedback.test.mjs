import test from 'node:test';
import assert from 'node:assert/strict';
import {mkdtemp,rm,readFile} from 'node:fs/promises';
import {join} from 'node:path';
import {tmpdir} from 'node:os';
import {executionContext} from '../agent/execution-context.mjs';
import {runnerRecovery} from '../agent/runner-recovery.mjs';
import {exclusiveDevice} from '../agent/device.mjs';
import {createPageTiming} from '../ios-page-timing.mjs';
import {informational} from '../agent/operation-feedback.mjs';
import {faultRuntime} from '../agent/fault-runtime.mjs';
import {createCourseSelection} from '../学什么测试用例仓库/pages/course-selection.mjs';
import {elementKey} from '../学什么测试用例仓库/pages/payment-web.mjs';
const repeat='您已成功报名过该班，无需重复报名';
const click=async()=>{};
test('only explicit rejection releases a different cart object; no repeat on uncertain or acknowledged commands',async()=>{
  const ctx=executionContext('a');
  const add=object=>ctx.once('add-course',click,{verify:true,object});
  await add('first');assert.equal(ctx.ledger()['add-course'],'pending');
  await assert.rejects(add('second'),{code:'WRITE_FENCED'});
  assert.throws(()=>ctx.resolveWrite('add-course','rejected','other'));
  ctx.resolveWrite('add-course','rejected','first');await assert.rejects(add('first'),{code:'WRITE_FENCED'});
  await add('second');ctx.resolveWrite('add-course','confirmed','second');await assert.rejects(add('third'),{code:'WRITE_FENCED'});
  for(const key of ['place-order','submit-required','save-address']){
    await ctx.once(key,click,{verify:true,object:'a'});assert.throws(()=>ctx.resolveWrite(key,'rejected','a'));
    await assert.rejects(ctx.once(key,click,{verify:true,object:'b'}),{code:'WRITE_FENCED'});
  }
  ctx.reset('other');await assert.rejects(ctx.once('add-course',async()=>{throw Error('timeout');},{verify:true,object:'first'}));
  assert.equal(ctx.ledger()['add-course'],'unknown');await assert.rejects(add('other'),{code:'WRITE_FENCED'});
});
test('only unambiguous safe notices allow dismissal',()=>{
  const dialog={count:1,label:'知道了',message:repeat};assert.ok(informational(dialog));
  for(const option of [{label:'确定'},{count:2},{unsafe:true},{message:'确认付款'},{message:'删除订单'},{message:'验证码'}])assert.ok(!informational({...dialog,...option}));
});
async function prepare(t){
  const caseRepo=await mkdtemp(join(tmpdir(),'notice-'));t.after(()=>rm(caseRepo,{recursive:true,force:true}));
  return async({message=repeat,offline=false,countChange=false,same=false,failed=false,partial=false}={})=>{
    const execution=executionContext('demo');execution.reset('case');const lease=exclusiveDevice();
    const taps=[];let course=0,dialog=false,added=false,clock=0,turns=0;
    const device={uncertain:()=>false,context:()=> 'WEBVIEW_5'};
    const recovery=runnerRecovery({id:'case',suite:'demo',caseRepo,device,config:{mode:'sdk',key:'dummy'},lease,offline,discoverOnSuccess:false,
      info:()=>({build:'one'}),accountScope:()=> 'account',timing:createPageTiming(),log(){},connect:async({device})=>({async close(){},async run({verify}){
        turns++;assert.ok((await device.call('go_back')).error);
        for(let i=0;i<(partial?1:2);i++){
          const read=await device.call('get_web_elements');if(!read.elements?.length)break;
          await device.call('click_element',{id:read.elements[0].id});
        }
        return {tokens:9,verified:await verify()};
      }})});
    const el=id=>({[elementKey]:id});
    const request=async(method,path,body)=>{
      lease.assertOwner();
      if(path==='/contexts')return ['WEBVIEW_5'];if(path==='/context')return;
      if(path==='/execute/sync'){
        if(body.script.includes('course-card__title'))return [1,2].map(i=>({name:'course'+i,el:el('open'+i)}));
        if(body.script.includes('footer-tool__cart-count'))return {name:'course'+course,code:same?'same':'key'+course,
          added,count:added&&!failed||countChange&&course===1&&!dialog&&taps.includes('dismiss')?1:0,
          action:!added&&el('add'),back:el('back'),dialog:dialog?{count:1,label:'知道了',message,button:el('dismiss')}:undefined};
        return true;
      }
      const id=path.split('/')[2];taps.push(id);
      if(id.startsWith('open'))course=+id.at(-1);
      else if(id==='add'){if(course===1)dialog=true;else added=true;}
      else if(id==='dismiss')dialog=false;
      else if(id!=='back')throw Error('unregistered click');
    };
    const runtime=faultRuntime({request,once:execution.once,resolveWrite:execution.resolveWrite,context:execution.current,recovery:()=>recovery});
    const page=createCourseSelection({request:runtime.request,beginPage:execution.begin,setStage(){},now:()=>clock+=20000,note(){}});
    let error,value;
    try{value=await page.addCourseFromList();}catch(e){error=e;}
    return {value,error,taps,turns,report:await recovery.finish(),operations:execution.operations(),caseRepo};
  };
}
test('MCP dismiss, explicit back and confirmed replacement generate a conditional offline path',async t=>{
  const run=await prepare(t);
  for(const offline of [false,true]){
    const f=await run({offline});assert.equal(f.error,undefined);assert.equal(f.value,'course2');
    assert.equal(f.turns,0);assert.deepEqual(f.taps,['open1','add','dismiss','back','open2','add']);
    assert.deepEqual(f.operations.map(e=>e.outcome),['rejected','confirmed']);
    assert.equal(f.report.agent.restored,1);assert.equal(f.report.agent.replays,Number(offline));
    if(!offline)assert.doesNotMatch(await readFile(join(f.caseRepo,f.report.agent.records[0].script),'utf8'),/WEBVIEW|key1|报名|account/);
  }
  const drift=await run({offline:true,message:'请稍后重试'});assert.equal(drift.error.code,'OPERATION_FEEDBACK');assert.deepEqual(drift.taps,['open1','add','dismiss']);assert.equal(drift.report.agent.replays,0);
});
test('notice alone cannot authorize retry or bypass an unchanged badge assertion',async t=>{
  const run=await prepare(t);
  for(const options of [{message:'网络异常'},{same:true},{countChange:true}]){
    const f=await run(options);assert.ok(f.error);assert.equal(f.taps.filter(id=>id==='add').length,1);
  }
  const f=await run({failed:true});assert.equal(f.error.code,'OPERATION_FEEDBACK');assert.equal(f.report.agent.restored,0);
  const offline=await run({offline:true});assert.equal(offline.report.agent.replays,0);assert.equal(offline.value,'course2');
});
