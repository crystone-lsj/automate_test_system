import test from 'node:test';
import assert from 'node:assert/strict';
import {mkdtemp,rm,readFile} from 'node:fs/promises';
import {tmpdir} from 'node:os';
import {join} from 'node:path';
import {faultRuntime} from '../agent/fault-runtime.mjs';
import {runnerRecovery} from '../agent/runner-recovery.mjs';
import {exclusiveDevice} from '../agent/device.mjs';
import {createPageTiming} from '../ios-page-timing.mjs';
import {paymentWeb} from '../学什么测试用例仓库/pages/payment-web.mjs';
import {createPendingPayment} from '../学什么测试用例仓库/pages/pending-payment.mjs';
import {nativeElements} from '../ios-mcp-device.mjs';

async function fixture(t) {
  const caseRepo=await mkdtemp(join(tmpdir(),'faults-'));
  t.after(()=>rm(caseRepo,{recursive:true,force:true}));
  const lease=exclusiveDevice(),timing=createPageTiming(),failedFaults=new Set();
  const f={caseRepo,clicks:[],connections:0,scriptWrites:0,step:0,errors:[],prompts:[]};
  let revision=0;
  const labels=()=>f.step===0?['我的订单','打开选项','立即支付','取消订单']:f.step===1?['我的订单','待付款','已付款']:['我的订单','待付款','您还没有待付款订单'];
  const source=()=>labels().map(label=>`<XCUIElementTypeStaticText visible="true" label="${label}" x="10" y="30" width="100" height="20"/>`).join('');
  const request=async(method,path)=>{
    lease.assertOwner();
    if(path==='/source')return source();
    if(method==='POST')f.scriptWrites++;
  };
  const device={session:()=> 'test-session',context:()=> 'NATIVE_APP',uncertain:()=>!!f.uncertain,timeout:()=>{f.uncertain=true;},settle:async()=>{},
    tools:()=>({invoke:async(name,args)=>{
      lease.assertOwner();
      if(name==='get_native_elements') {
        revision++;
        const elements=nativeElements(source()).map((el,i)=>({...el,id:`temporary-${revision}-${i}`}));
        return {surface:'NATIVE_APP',page:'NATIVE_APP',total:elements.length,elements,blocked:!!f.protected};
      }
      assert.equal(name,'click_element');assert.equal(args.id,`temporary-${revision}-1`);
      f.clicks.push(labels()[1]);f.step++;return {};
    }})};
  async function connect({device}) {
    f.connections++;
    return {async run({goal,verify}) {
      f.prompts.push(goal);
      for(let i=0;i<(f.partial?1:2);i++){
        const data=await device.call('get_native_elements');
        if(!data.elements)throw Error('read failed');
        const target=data.elements[1];
        if(i===0) for(const e of data.elements.slice(2)) assert.equal(e.clickable,false);
        const result=await device.call('click_element',{id:target.id});
        if(result.error)throw Error('click rejected');
        if(result.goalReached){
          const later=await device.call('scroll_page',{direction:'down'});assert.ok(later.error);
          break;
        }
      }
      return {verified:await verify(),tokens:33};
    },async close(){}};
  }
  f.run=async(id,offline=false)=>{
    f.step=0;timing.begin('测试');
    const recovery=await runnerRecovery({id,suite:f.suite??'synthetic',accountScope:()=>f.account,info:()=>({build:f.build}),caseRepo,config:{key:'fake',mode:'sdk'},lease,timing,request,device,offline,connect,failedFaults});
    const runtime=faultRuntime({request,mobile:async()=>{},recovery:()=>recovery});
    const {wait}=paymentWeb(runtime.request);
    const read=()=>runtime.request('GET','/source');
    const body=runtime.instrument({
      async arbitrary(){
        await runtime.request('POST','/element/previous/click');
        const rows=await wait(async()=> (await read()).includes('还没有') && [],'未识别待支付列表或空态',1);
        await runtime.request('POST','/element/next/click');return rows;
      },
      async readOnly(){if(!(await read()).includes('还没有'))throw Error('无法找到目标列表');return 'success';},
      async writes(){await runtime.request('POST','/element/submit/click');await read();throw Error('失败');},
      async badAssertion(){await read();assert.fail('业务断言失败');},
      async triesToWrite(){if((await read()).includes('还没有'))await runtime.request('POST','/element/submit/click');else throw Error('无法找到目标');},
    });
    return {body,recovery,runtime,report:async()=> (await recovery.finish(true)).agent};
  };
  return f;
}

test('timeout without checkpoints resumes with the original [] value, saves and replays across cases',async t=>{
  const f=await fixture(t);
  for(const offline of [false,true]) {
    const {body,report}=await f.run(offline?'case-b':'case-a',offline);
    assert.deepEqual(await body.arbitrary(),[]);
    const data=await report();assert.equal(data.restored,1);assert.equal(data.replays,Number(offline));
    assert.equal(data.diagnostics[0].status,'recovered');assert.equal(data.tokens,offline?0:33);
    if(!offline){
      const path=await readFile(join(f.caseRepo,data.records[0].script),'utf8');
      assert.equal(JSON.parse(path).steps.length,2);assert.doesNotMatch(path,/打开选项|待付款|temporary|test-session/);
    }
  }
  assert.match(f.prompts[0],/未识别待支付列表或空态/);
  assert.equal(f.connections,1);assert.equal(f.scriptWrites,4);
  assert.deepEqual(f.clicks,['打开选项','待付款','打开选项','待付款']);
});

test('unregistered page method can be restored using its own read check',async t=>{
  const f=await fixture(t);const {body,report}=await f.run('plain');
  assert.equal(await body.readOnly(),'success');assert.equal((await report()).restored,1);
});
test('an unverified path is not saved, the terminal catch and the next case do not pay again',async t=>{
  const f=await fixture(t);f.partial=true;
  for(const id of ['a','b']) {
    const {body,recovery,report}=await f.run(id);
    const error=await body.arbitrary().catch(e=>e);assert.equal(error.code,'UI_WAIT_TIMEOUT');
    assert.equal(await recovery.exception(error),false);
    const data=await report();assert.equal(data.restored,0);assert.ok(!data.records[0]?.script);
  }
  assert.equal(f.connections,1);assert.equal(f.scriptWrites,2);
});
test('no retry of mutations, assertions, protected pages or uncertain commands',async t=>{
  const f=await fixture(t);const {body}=await f.run('unsafe');
  await assert.rejects(body.writes());await assert.rejects(body.badAssertion());
  f.protected=true;await assert.rejects(body.readOnly());f.protected=false;
  f.uncertain=true;await assert.rejects(body.readOnly());
  assert.equal(f.scriptWrites,1);assert.equal(f.connections,0);
});
test('the verification callback cannot turn a read into a write after recovery',async t=>{
  const f=await fixture(t);const {body,report}=await f.run('mutation');
  await assert.rejects(body.triesToWrite());assert.equal(f.scriptWrites,0);assert.equal((await report()).restored,0);
});
test('the real pending page resumes after an unregistered failure and still uses the original parser',async t=>{
  const f=await fixture(t);const {runtime,report}=await f.run('cart-from-home');let ms=0;
  const commands=[];
  const pending=createPendingPayment({navigation:{backToTabs:async()=>commands.push('back-to-tabs')},request:runtime.request,mobile:async name=>{commands.push(name);return {bundleId:'com.student.learnwhat'};},now:()=>ms+=25000,
    openMyTab:async()=>{},find:async()=> 'original-entry',command:async id=>commands.push(id),beginPage(){},note(){}});
  assert.deepEqual(await pending.snapshot(),[]);
  assert.equal(commands.filter(c=>c==='original-entry').length,1);assert.deepEqual(commands,['original-entry','back-to-tabs']);
  assert.equal((await report()).restored,1);
});

test('a second suite revalidates shared navigation offline against its own predicate',async t=>{
  const f=await fixture(t);f.account='student-a';f.build='v1';
  const first=await f.run('first');assert.deepEqual(await first.body.arbitrary(),[]);await first.report();
  f.suite='second-suite';
  const second=await f.run('second',true);assert.deepEqual(await second.body.arbitrary(),[]);
  const report=await second.report();assert.equal(report.records[0].shared,true);assert.equal(report.tokens,0);
  f.suite='third-suite';f.account='student-b';
  const other=await f.run('third',true);await assert.rejects(other.body.arbitrary());
  f.account='student-a';f.build='v2';
  const updated=await f.run('fourth',true);await assert.rejects(updated.body.arbitrary());
  assert.equal(f.connections,1);assert.equal(f.clicks.length,4);
});
