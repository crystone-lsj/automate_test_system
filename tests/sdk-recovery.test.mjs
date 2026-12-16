import test from 'node:test';
import assert from 'node:assert/strict';
import { mkdtemp,readFile,rm } from 'node:fs/promises';
import { join } from 'node:path';
import { tmpdir } from 'node:os';
import { sdkRecoveryDevice } from '../agent/sdk-recovery.mjs';
import { createTakeover } from '../agent/takeover.mjs';
import { exclusiveDevice, recoveryDevice } from '../agent/device.mjs';
import { createPageTiming } from '../ios-page-timing.mjs';

async function setup(t) {
  const caseRepo=await mkdtemp(join(tmpdir(),'sdk-runner-'));
  t.after(()=>rm(caseRepo,{recursive:true,force:true}));
  const lease=exclusiveDevice();
  const f={caseRepo,lease,index:0,clicks:0,connections:0,context:'WEBVIEW_12',labels:['阅读下一页','收起说明'],switches:[]};
  let revision=0;
  const bindings={session:()=> 'borrowed',context:()=>f.context,uncertain:()=>!!f.uncertain,timeout:()=>{f.uncertain=true;},
    settle:async()=>{},tools:({session,initialContext,agentOnly})=>{
      assert.equal(session,'borrowed');assert.ok(agentOnly);
      let current=initialContext;
      return {async invoke(name,args) {
        lease.assertOwner();
        if (name==='get_native_elements') return {surface:'NATIVE_APP',elements:[],total:0,blocked:f.protected};
        if (name==='get_webviews') return {webviews:[{id:'WEBVIEW_22',url:'https://example.org/catalog'}]};
        if (name==='switch_context') {current=args.id;f.switches.push(current);return {context:current};}
        if (name==='get_web_elements') {
          const label=f.labels[f.index];
          const elements=[{role:'button',id:'background',label:'后台私人文字',clickable:true}];
          for (let i=0;label && i<(f.duplicate?2:1);i++) elements.push({role:'button',label,clickable:true,dialog:true,id:`temporary-${++revision}`});
          return {surface:current,page:'/learningIndex',elements,total:elements.length};
        }
        if (name==='click_element') {
          assert.equal(args.id,`temporary-${revision}`);
          f.clicks++;if (!f.noChange) f.index++;
          if (f.timeout) throw Error('uncertain write');
          return {};
        }
        throw Error(name);
      }};
    }};
  f.sdkDevice=sdkRecoveryDevice(bindings);
  f.agent=(overrides={})=>createTakeover({id:'hw-03',lease,caseRepo,remaining:n=>n,log:()=>{},
    observe:recoveryDevice(bindings),sdkDevice:f.sdkDevice,config:{key:'local',mode:'sdk'},
    connect:async({device})=>{
      f.connections++;
      return {async run({goal,verify}) {
        assert.doesNotMatch(goal,/收起说明|阅读下一页/);
        for (let i=0;i<2;i++) {
          const data=await device.call('get_web_elements');
          assert.doesNotMatch(JSON.stringify(data),/后台私人文字/);
          if(!data.elements?.length) break;
          const result=await device.call('click_element',{id:data.elements[0].id});
          if (f.failAfter || result.error) throw Error('gateway or device failure');
        }
        return {verified:await verify(),tokens:42};
      },async close(){f.closed=true;}};
    },...overrides});
  f.guard=agent=>agent.checkpoint('遮挡',{goal:'clear-overlay'});
  return f;
}

test('generic SDK handles an unknown dialog, waits for original pass and replays without a key or stable IDs',async t=>{
  const f=await setup(t);
  for (const offline of [false,true]) {
    f.index=0;f.context=offline?'WEBVIEW_51':'WEBVIEW_12';
    const agent=f.agent(offline?{config:{mode:'sdk'},canUseModel:()=>false}:{});
    const guard=f.guard(agent);
    assert.ok(await guard.recover({check:()=>f.index===2}));
    assert.equal(f.index,2);guard.passed();
    const report=await agent.finish();
    assert.equal(report.tokens,offline?0:42);assert.equal(report.calls,offline?0:1);
    assert.equal(report.replays,Number(offline));assert.equal(report.restored,1);
    if (!offline) {
      const text=await readFile(join(f.caseRepo,report.records[0].script),'utf8');
      assert.doesNotMatch(text,/WEBVIEW|temporary|阅读|说明|borrowed|background/);
      assert.equal(JSON.parse(text).steps.length,2);
    }
  }
  assert.equal(f.connections,1);assert.equal(f.clicks,4);assert.ok(f.closed);
});

test('no promotion on a model claim alone; offline miss does not reconnect',async t=>{
  const f=await setup(t);const agent=f.agent();
  await f.guard(agent).recover({check:()=>true});
  assert.equal((await agent.finish()).records[0].status,'unverified');
  f.index=0;
  assert.equal(await f.guard(f.agent({canUseModel:()=>false})).recover(),false);
  assert.equal(f.clicks,2);assert.equal(f.connections,1);
});

test('protected, ambiguous or uncertain states cannot trigger unsafe clicks',async t=>{
  for (const state of [{protected:true},{duplicate:true},{uncertain:true},{labels:['确认提交']},{labels:['支付订单']}]) {
    const f=Object.assign(await setup(t),state);
    const agent=f.agent();await f.guard(agent).recover();
    assert.equal(f.clicks,0);assert.equal((await agent.finish()).restored,0);assert.ok(!f.lease.busy());
  }
});

test('auto mode never sends a second decision after a write or uncertain result',async t=>{
  for (const timeout of [false,true]) {
    const f=Object.assign(await setup(t),{failAfter:true,timeout});let fallback=0;
    const agent=f.agent({config:{mode:'auto',key:'local'},provider:()=>{fallback++;throw Error();}});
    assert.equal(await f.guard(agent).recover(),false);
    assert.equal(fallback,0);assert.equal(f.clicks,1);assert.ok(f.closed);assert.equal(f.lease.busy(),false);
    assert.equal((await agent.finish()).unknownUsage,1);
  }
});

test('a replay diverging after the first tap does not restart the model or repeat the tap',async t=>{
  const f=await setup(t);const first=f.agent();const guard=f.guard(first);
  await guard.recover();guard.passed();await first.finish();
  f.index=0;f.labels[1]='新的第二页';
  const second=f.agent();assert.equal(await f.guard(second).recover(),false);
  assert.equal(f.clicks,3);assert.equal(f.connections,1);assert.equal((await second.finish()).calls,0);
});

test('context is restored before the script verifies and timer resumes even on failure',async t=>{
  const f=await setup(t);
  const agent=f.agent({connect:async({device})=>({async run({verify}){
    await device.call('get_webviews');await device.call('switch_context',{id:'WEBVIEW_22'});
    return {verified:await verify(),tokens:3};
  },async close(){}})});
  let checked=false;
  await agent.checkpoint('学习页').recover({check:()=>{checked=f.switches.at(-1)==='WEBVIEW_12';return true;}});
  assert.ok(checked);assert.deepEqual(f.switches,['WEBVIEW_22','WEBVIEW_12']);
  let ms=0;const timing=createPageTiming(()=>ms);timing.begin('页面',{timeout:20000});ms+=5000;
  await assert.rejects(timing.pause(async()=>{ms+=54000;assert.equal(timing.remaining(30000),15000);throw Error('offline');}));
  assert.equal(timing.remaining(30000),15000);ms+=15000;assert.throws(()=>timing.remaining(1),/超过/);
});

test('automatic fallback re-observes before requesting a restricted decision after SDK startup failure',async t=>{
  const f=await setup(t);let seen=0,proposed=0;
  const agent=f.agent({config:{mode:'auto',key:'local'},connect:async()=>{throw Error('startup failure');},
    observe:async()=>({summary:{actions:['open-learning'],kind:'navigation'},signature:String(++seen>0),execute:async()=>true}),
    provider:config=>({async decide(){assert.equal(config.mode,'responses');assert.ok(seen>=2);proposed++;return {action:'stop',tokens:5};},async close(){}})});
  await agent.checkpoint('学习页').recover();
  assert.equal(proposed,1);assert.equal((await agent.finish()).tokens,5);assert.equal(f.clicks,0);
});

test('the device refuses a third identical ineffective click and no path is promoted',async t=>{
  const f=await setup(t);f.noChange=true;
  const agent=f.agent({connect:async({device})=>({async run(){
    for(let i=0;i<2;i++) {
      const {elements}=await device.call('get_web_elements');
      await device.call('click_element',{id:elements[0].id});
    }
    assert.ok((await device.call('get_web_elements')).error);
    return {verified:false,tokens:8};
  },async close(){}})});
  await f.guard(agent).recover();assert.equal(f.clicks,2);
  assert.equal((await agent.finish()).records[0].status,'unverified');
});

test('a missing pre-click navigation target can trigger SDK recovery and a verified replay, without repeating business clicks',async t=>{
  const f=await setup(t);
  for(const offline of [false,true]) {
    f.index=0;
    const agent=f.agent({canUseModel:()=>!offline});
    const result=await agent.fault(Error('入口缺失'),{signature:'navigation',label:'入口缺失',check:async()=>({ok:f.index===2})});
    assert.equal(result.ok,true);
    const report=await agent.finish();
    assert.equal(report.diagnostics[0].status,'recovered');assert.equal(report.restored,1);
    assert.equal(report.replays,Number(offline));assert.equal(report.tokens,offline?0:42);
  }
  assert.equal(f.connections,1);assert.equal(f.clicks,4);
});
