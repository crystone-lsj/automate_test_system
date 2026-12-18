import test from 'node:test';
import assert from 'node:assert/strict';
import {mkdtemp,rm,readFile} from 'node:fs/promises';
import {tmpdir} from 'node:os';
import {join} from 'node:path';
import {faultRuntime} from '../agent/fault-runtime.mjs';
import {runnerRecovery} from '../agent/runner-recovery.mjs';
import {exclusiveDevice} from '../agent/device.mjs';
import {createPageTiming} from '../ios-page-timing.mjs';
import {createPendingPayment,emptyOrderEvidence} from '../学什么测试用例仓库/pages/pending-payment.mjs';
import {nativeElements} from '../ios-mcp-device.mjs';

const xml=(role,label)=>`<XCUIElementType${role} visible="true" label="${label}" x="20" y="80" width="100" height="44"/>`;
const tree=xml('StaticText','我的订单')+xml('StaticText','待付款')+xml('Button','去选课')+xml('StaticText','去选课');
const lines=['我的订单','待付款','您还没有待付款订单','去选课'].map(label=>({label,confidence:1}));
const list={id:'WEBVIEW_1',url:'https://example.invalid/multi-h5/parent/classList'};

test('empty evidence needs the correct tab message, no live payment actions, and one real button',()=>{
  assert.ok(emptyOrderEvidence(tree,lines));
  for(const bad of [[],lines.slice(0,2),lines.map(l=>({...l,confidence:0.3})),lines.map(l=>({...l,label:l.label.replace('没有待付款','没有已付款')}))])assert.equal(emptyOrderEvidence(tree,bad),false);
  for(const bad of [tree+xml('Button','去选课'),tree+xml('Button','立即支付'),tree+xml('Alert','立即支付'),tree.replace('TypeButton','TypeStaticText')])assert.equal(emptyOrderEvidence(bad,lines),false);
});
async function setup(t) {
  const caseRepo=await mkdtemp(join(tmpdir(),'order-navigation-'));
  t.after(()=>rm(caseRepo,{recursive:true,force:true}));
  const f={clicks:0,turns:0,caseRepo};
  f.start=(offline=false)=>{
    let revision=0,clicked=false,ms=0;
    const lease=exclusiveDevice(),timing=createPageTiming();
    const device={session:()=> 'mock',context:()=> 'NATIVE_APP',uncertain:()=>false,timeout(){},settle:async()=>{},
      tools:()=>({invoke:async(name,args)=>{
        lease.assertOwner();
        if(name==='get_native_elements') {
          const id=++revision;
          const elements=nativeElements(tree).map((el,i)=>({...el,id:`${id}-${i}`}));
          return {surface:'NATIVE_APP',page:'NATIVE_APP',elements,total:elements.length};
        }
        assert.equal(name,'click_element');assert.equal(args.id,`${revision}-2`);
        f.clicks++; clicked=true;return {};
      }})};
    const connect=async({device})=>({close:async()=>{},run:async({goal,verify})=>{
      f.turns++;assert.match(goal,/去选课/);assert.match(goal,/课程列表/);
      const data=await device.call('get_native_elements');
      assert.deepEqual(data.elements.filter(el=>el.clickable).map(el=>el.role),['Button']);
      for(const i of [1,3])assert.ok((await device.call('click_element',{id:data.elements[i].id})).error);
      const hit=await device.call('click_element',{id:data.elements[2].id});assert.ok(hit.goalReached);
      assert.ok((await device.call('click_element',{id:data.elements[2].id})).error);
      return {tokens:9,verified:await verify()};
    }});
    const recovery=runnerRecovery({id:offline?'b':'a',caseRepo,lease,timing,device,config:{key:'fake'},connect,offline,suite:'parent-payment'});
    const runtime=faultRuntime({recovery:()=>recovery,request:async()=>tree,mobile:async name=>{
      if (name==='getContexts')return clicked?[list]:[];
      return {bundleId:'com.student.learnwhat'};
    }});
    const page=createPendingPayment({navigation:{backToTabs:async()=>{}},...runtime,now:()=>ms+=26000,recognize:async()=>lines,openMyTab:async()=>{},find:async()=> 'entry',command:async()=>{},beginPage(){},note(){}});
    return {page,recovery};
  };
  return f;
}
test('missing XML text: keep the OCR baseline, click the Button, verify a new class list, then reuse the path',async t=>{
  const f=await setup(t);
  for(const offline of [false,true]) {
    const {page,recovery}=f.start(offline);assert.deepEqual(await page.snapshot(),[]);
    const {agent}=await recovery.finish();assert.equal(agent.restored,1);assert.equal(agent.replays,Number(offline));
    assert.equal(agent.records[0].actions[0].target,'去选课');
    if(!offline)assert.doesNotMatch(await readFile(join(f.caseRepo,agent.records[0].script),'utf8'),/WEBVIEW_|去选课|example.invalid/);
  }
  assert.equal(f.turns,1);assert.equal(f.clicks,2);
});
test('after a payment attempt an empty page never clicks 去选课 or satisfies the new-order assertion',async t=>{
  const f=await setup(t);const {page}=f.start();
  await assert.rejects(page.verifyNew([],{cents:100,courses:['课程']}),/未新增/);
  assert.equal(f.clicks,0);assert.equal(f.turns,0);
});
test('offline with no learned route can use the confirmed observation without claiming a tap',async t=>{
  const f=await setup(t);const {page,recovery}=f.start(true);
  assert.deepEqual(await page.snapshot(),[]);
  assert.equal(f.clicks,0);assert.equal((await recovery.finish()).agent.restored,0);
});
