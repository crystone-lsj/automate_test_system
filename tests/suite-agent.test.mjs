import test from 'node:test';
import assert from 'node:assert/strict';
import {mkdtemp,writeFile,readFile,rm} from 'node:fs/promises';
import {join} from 'node:path';
import {tmpdir} from 'node:os';
import {execFile} from 'node:child_process';
import {promisify} from 'node:util';
import {executionMode,suiteAgent,runTools,interruptibleApp} from '../agent/suite-agent.mjs';
import {aiScheduler} from '../agent/ai-scheduler.mjs';
import parent from '../学什么测试用例仓库/cases/parent-payment.mjs';
import checkout from '../学什么测试用例仓库/cases/checkout-branches.mjs';
test('checkout preserves empty-state and payment order without a scheduling model call',async()=>{
  const agent=suiteAgent({suite:checkout,connect:assert.fail,scheduler:aiScheduler()});
  const remaining=[...checkout.cases];
  while(remaining.length)assert.equal(await agent.select(remaining),remaining.shift());
});
const exec=promisify(execFile);
function fixture(actions=[],scheduler=aiScheduler()) {
  const f={opened:0,closed:0,observations:[],scheduler};
  f.agent=suiteAgent({suite:parent,scheduler,log:()=>{},connect:async()=>{
    f.opened++;
    return {async decide({summary,planning}){
      assert.ok(planning);f.observations.push(structuredClone(summary));
      return {tokens:250000,action:actions.shift()??summary.actions[0]};
    },async close(){f.closed++;}};
  }});return f;
}
test('5.1 one suite session selects a task, pauses before any error, observes, replans and keeps completed tools',async()=>{
  const f=fixture(['case:empty-cart-to-checkout','prepare-session','script:read','pause','observe','scroll:down','resume','replan','script:verify']);
  const {agent}=f;const selected=await agent.select(parent.cases);assert.equal(selected.id,'empty-cart-to-checkout');
  await agent.begin(selected,{startup:true});let reads=0,moves=0;
  await runTools([{action:'read',run:()=>reads++},{action:'verify',run:()=>assert.equal(reads,1)}],{
    beforeTool:step=>agent.before(step,{inspect:async()=>({actions:['scroll:down'],signature:'one',summary:{surface:'web'}}),
      operate:async(action,key)=>{assert.equal(key,'one');assert.equal(action,'scroll:down');moves++;return true;}}),afterTool:agent.complete});
  agent.end(selected.id,'通过');await agent.begin(parent.cases[0],{startup:false});
  assert.deepEqual(f.observations.at(-1).history[0].completed,['read','verify']);
  assert.equal(f.opened,1);assert.equal(moves,1);assert.ok(f.scheduler.summary().tokens>200000);
  await agent.close();await agent.close();assert.equal(f.closed,1);
});
test('5.1 blocks out-of-order operations, loops, cycles and explicit limits',async()=>{
  for(const [actions,reason] of [[['script:submit'],/未注册/],[['observe','observe','observe'],/无页面进展/],[['stop'],/停止/]]){
    const {agent}=fixture(['prepare-session',...actions]);await agent.begin(parent.cases[0],{startup:true});
    await assert.rejects(agent.before({action:'read'},{inspect:async()=>undefined}),reason);
  }
  const {agent}=fixture([],aiScheduler(10));await agent.begin(parent.cases[0],{startup:true});
  await assert.rejects(agent.before({action:'read'}),/预算/);
  await assert.rejects(runTools([{action:'a',requires:['b'],run:assert.fail},{action:'b',run:assert.fail}],{}),/循环依赖/);
  assert.equal(executionMode({mode:'script',key:'dummy'}),'script');
  assert.equal(executionMode({key:'dummy'}),'agent');assert.equal(executionMode({offline:true,key:'dummy'}),'recovery');
  assert.throws(()=>executionMode({mode:'agent',offline:true}),/联网权限/);
});
test('5.1 payment tools allow reordering independent checks, fence handoff and keep original assertion',async()=>{
  const events=[];const step=(name,value)=>async()=>{events.push(name);return value;};
  const app={pendingPayment:{snapshot:step('before',[]),verifyNew:async(rows,receipt)=>{assert.deepEqual(rows,[]);assert.equal(receipt,12);events.push('verified');}},
    courseSelection:{openCartFromHome:step('cart'),cartIsEmpty:step('empty',false),checkoutCart:step('checkout')},
    orderConfirmation:{manageAndSelect:step('manage',['course']),withOrder:async(_,run)=>run(),inspectChannels:step('channels',['微信支付']),exerciseOptions:step('options'),launchUnpaid:step('handoff',12)}};
  const tc=parent.cases.find(c=>c.id==='cart-from-home'),f=fixture(['prepare-session','script:snapshot-unpaid','script:select-home-cart','script:manage-cart','script:checkout-cart','script:exercise-options']);
  await f.agent.begin(tc,{startup:true});
  await runTools(tc.agentTools(app),{input:{course:'private-course',address:'private-address'},beforeTool:s=>f.agent.before(s,{inspect:assert.fail}),afterTool:f.agent.complete});
  assert.deepEqual(events,['before','cart','empty','manage','checkout','options','channels','handoff','verified']);
  assert.ok(!f.observations.at(-2).actions.includes('observe'));
  assert.equal(f.observations.at(-2).task.evidence['inspect-channels'],'wechat-only');
  assert.doesNotMatch(JSON.stringify(f.observations),/private-course|private-address/);
});
test('5.1 real runner starts planning before the driver, chooses suite order when opted in and bypasses the model on normal default runs',async t=>{
  const dir=await mkdtemp(join(tmpdir(),'lead-'));t.after(()=>rm(dir,{recursive:true,force:true}));
  await writeFile(join(dir,'app.mjs'),`export function createApp(){return {prepareForBusinessTests:async()=>{}}}`);
  await writeFile(join(dir,'suites.mjs'),`export const suites=[{id:'demo',title:'演示回归',cases:['first','second'].map(id=>({id,title:id,run:async()=>console.log('RUN-'+id)}))}];`);
  for(const mode of ['proactive','agent','script']){
    const file=join(dir,mode+'.xml');
    const {stdout}=await exec(process.execPath,['--import','./tests/phase48/mock-host.mjs','ios-ipa-smoke.mjs','--installed'],{env:{PATH:process.env.PATH,HOME:dir,IOS_TEST_SUITE:'demo',IOS_CODEX_MODE:mode==='proactive'?'agent':mode,IOS_AGENT_PROACTIVE:mode==='proactive'?'1':'0',IOS_TEST_CASE_REPO:dir,IOS_SMOKE_REPORT_PATH:file},timeout:16000});
    const xml=await readFile(file,'utf8');assert.match(xml,/failures="0"/);
    if(mode==='proactive'){
      assert.equal(stdout.match(/MOCK_SESSION_OPEN/g)?.length,1);assert.equal(stdout.match(/MOCK_SESSION_CLOSE/g)?.length,1);
      assert.ok(stdout.indexOf('prepare-session')<stdout.indexOf('测试设备'));assert.ok(stdout.indexOf('RUN-second')<stdout.indexOf('RUN-first'));
      assert.match(xml,/script:run-case/);assert.match(xml,/resume-session/);
      const html=join(dir,'report.html');await exec('python3',['ios-report.py',file,html,'mock','0']);assert.match(await readFile(html,'utf8'),/主 Agent/);
    }else{assert.doesNotMatch(stdout,/MOCK_SESSION_OPEN|主 Agent/);assert.ok(stdout.indexOf('RUN-first')<stdout.indexOf('RUN-second'));}
  }
});

test('5.1 legacy JS yields between page calls and cannot mask a failed assertion',async()=>{
  const {agent}=fixture(['prepare-session','script:page.open','pause','resume','script:page.check']);
  await agent.begin(parent.cases[0],{startup:true});
  let count=0;
  const app=interruptibleApp({page:{async open(){count++;return 7;},async check(id){assert.equal(id,7);assert.fail('真实断言失败');}}},
    {beforeTool:step=>agent.before(step),afterTool:agent.complete});
  const id=await app.page.open();await assert.rejects(app.page.check(id),/真实断言失败/);
  assert.equal(count,1);await agent.close();
});
test('5.1 the planner can reuse a validated route or request a fresh execution without replacing the thread',async()=>{
  const f=fixture(['prepare-session','reuse-path','fresh-script']);await f.agent.begin(parent.cases[0],{startup:true});
  assert.ok(await f.agent.path('verified',['open-learning']));
  assert.equal(await f.agent.path('verified',['open-learning']),false);assert.equal(f.opened,1);await f.agent.close();
});
