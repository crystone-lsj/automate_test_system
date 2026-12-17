import test from 'node:test';
import assert from 'node:assert/strict';
import { executionContext, canResume, faultIdentity } from '../agent/execution-context.mjs';
import { observePage } from '../agent/page-observer.mjs';
import { actionPolicy } from '../agent/action-policy.mjs';
import { aiScheduler } from '../agent/ai-scheduler.mjs';
import { createTakeover } from '../agent/takeover.mjs';
import { exclusiveDevice } from '../agent/device.mjs';
import { faultRuntime } from '../agent/fault-runtime.mjs';
import { poll } from '../学什么测试用例仓库/pages/poll.mjs';
import parent from '../学什么测试用例仓库/cases/parent-payment.mjs';

const page={stepId:'pending-orders-before',pageId:'pending-orders',phase:'precondition',expectedState:'list-or-empty'};
test('AT-01/19 display labels do not control recovery or leak into the model context',async()=>{
  const context=executionContext(parent.id);
  const ids=new Set();
  const runtime=faultRuntime({context:context.current,request:async()=>true,recovery:()=>({handled:()=>false,
    fault:async(_,options)=>{ids.add(options.signature);return {ok:true,value:[]};}})});
  for(const title of ['我的 · 待支付','下单前 · 记录待付款订单','确认支付 · 提交']) {
    context.reset('cart-from-home');context.begin(title,page);
    assert.ok(!JSON.stringify(context.info()).includes(title));
    assert.deepEqual(await runtime.request.attempt(title,async()=>{await runtime.request('GET','/source');throw Error(title);},async()=>false),[]);
  }
  assert.equal(ids.size,1);
  for(const phase of ['handoff','manual','submission'])assert.equal(canResume({phase}),false);
  assert.equal(canResume({phase:'assertion',intent:'observe'}),true);
});

test('AT-02 native, web and OCR stop on the first conclusive evidence, including empty values',async()=>{
  const calls=[];
  const result=await observePage('orders',{
    native:()=>{calls.push('native');}, web:()=>{calls.push('web');return {status:'UNKNOWN'};},
    ocr:()=>{calls.push('ocr');return {status:'MATCHED',value:[]};},image:assert.fail,vision:assert.fail,
  });
  assert.deepEqual(result.value,[]);assert.equal(result.source,'ocr');assert.deepEqual(calls,['native','web','ocr']);
  assert.equal((await observePage('orders',{native:()=>({status:'MISMATCHED'}),ocr:assert.fail})).status,'MISMATCHED');
  assert.equal((await observePage('orders',{})).status,'UNKNOWN');
});

test('AT-06 different parent cases reuse one diagnosis; changed evidence reopens admission',async()=>{
  const scheduler=aiScheduler(20),context=executionContext(parent.id);
  let calls=0;
  async function run(id,signature) {
    context.reset(id);context.begin(`支付 ${id}`,page);
    const agent=createTakeover({id,config:{key:'fake',mode:'sdk'},scheduler,info:()=>context.info({build:'a'}),
      lease:exclusiveDevice(),log:()=>{},observe:async()=>({signature,summary:{kind:'navigation'}}),
      provider:()=>({async decide(){calls++;return {tokens:10,action:'unknown'};},async close(){}})});
    assert.equal(await agent.exception(Error('unknown')),false);
    return agent.finish();
  }
  for(const {id} of parent.cases)await run(id,'same');
  assert.equal(calls,1);assert.equal(scheduler.summary().avoided,parent.cases.length-1);
  await run('changed','different');assert.equal(calls,2);
  const last=await run('other','changed-again');assert.equal(last.calls,0);assert.match(last.diagnostics[0].skip,/预算/);
  assert.notEqual(faultIdentity({build:'a'},'error','same'),faultIdentity({build:'b'},'error','same'));
});

test('AT-12 optional navigation cannot overwrite a matched empty observation',async()=>{
  let explored=0,failed=0;
  const runtime=faultRuntime({request:async()=>true,recovery:()=>({handled:()=>false,fault:()=>failed++,explore:()=>{explored++;throw Error('unavailable');}})});
  const result=await poll(runtime.request)(async()=>{
    await runtime.request('GET','/source');
    return {status:'MATCHED',value:[],route:{prepare:async()=>async()=>false}};
  },'未识别订单');
  assert.deepEqual(result,[]);assert.equal(explored,1);assert.equal(failed,0);
});

test('AT-14 unknown and successful writes are both fenced until the next case',async()=>{
  const context=executionContext(parent.id);let count=0;
  await assert.rejects(context.once('order',async()=>{count++;throw Error('timeout');}));
  assert.equal(context.ledger().order,'unknown');
  await assert.rejects(context.once('order',async()=>count++),{code:'WRITE_FENCED'});
  context.reset('next');await context.once('order',async()=>count++);
  await assert.rejects(context.once('order',async()=>count++),{code:'WRITE_FENCED'});
  assert.equal(count,2);assert.equal(context.ledger().order,'confirmed');
});

test('L1 navigation, L2 explicit radio choices and L3/L4 mutation boundaries',()=>{
  for(const label of ['查看优惠券','去选课','待付款','返回'])assert.ok(actionPolicy({label}).allowed);
  for(const label of ['已拍全，直接提交','确认支付','立即付款','加入选课单','取消订单','保存地址','删除'])assert.ok(!actionPolicy({label}).allowed);
  const radio={role:'radio',label:'微信支付'};
  assert.ok(!actionPolicy(radio).allowed);assert.ok(actionPolicy(radio,['微信支付']).allowed);
  assert.ok(!actionPolicy({...radio,role:'Button'},['微信支付']).allowed);
});
