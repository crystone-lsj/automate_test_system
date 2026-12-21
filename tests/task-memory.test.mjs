import test from 'node:test';
import assert from 'node:assert/strict';
import {mkdtempSync,rmSync,readFileSync,readdirSync,writeFileSync} from 'node:fs';
import {tmpdir} from 'node:os';
import {resolve,join} from 'node:path';
import {taskMemory} from '../agent/task-memory.mjs';
import {suiteAgent,runTools} from '../agent/suite-agent.mjs';
import {executionContext} from '../agent/execution-context.mjs';
import {aiScheduler} from '../agent/ai-scheduler.mjs';
import {createBusiness} from '../analysis/workspace.mjs';
import suite from '../学什么测试用例仓库/cases/parent-payment.mjs';
const cases=['cart-from-home','empty-cart-to-checkout'].map(id=>suite.cases.find(c=>c.id===id)),[first,second]=cases;
const repo=resolve('学什么测试用例仓库');
function fixture(t){
  const tools=mkdtempSync(join(tmpdir(),'memory54-'));
  t.after(()=>rmSync(tools,{recursive:true,force:true}));
  const rules=JSON.parse(readFileSync(join(repo,'requirements',suite.id,'goals.json'))).memoryRules;
  const open=overrides=>taskMemory({tools,suite:suite.id,account:'fake-account',build:'test',revision:'r1',rules,log:()=>{},...overrides});
  const files=()=>readdirSync(tools,{recursive:true}).filter(p=>p.endsWith('.json')).map(p=>join(tools,p));
  return {tools,open,files};
}
test('5.4 confirmed strategy guides the next real payment tool graph and live channels can differ',async t=>{
  const {tools,open}=fixture(t), memory=open(),business=await createBusiness({tools,repo,suite,offline:true});
  const starts=[],checks=[];
  const agent=suiteAgent({business,suite,scheduler:aiScheduler(),log:()=>{},connect:async()=>({async decide({summary}){
    if(summary.phase==='start')starts.push(structuredClone(summary.memory));
    let action=summary.actions[0];
    if(summary.actions.includes('script:exercise-options')&&summary.actions.includes('script:inspect-channels')){
      action=summary.memory.rules.length?'script:'+summary.memory.rules[0].action:'script:exercise-options';
    }
    return {action,tokens:1};
  }})});
  agent.bindMemory(memory);memory.start(cases);
  for(const tc of cases){
    const app={openCartFromMy:async()=>{},pendingPayment:{snapshot:async()=>[],verifyNew:async()=>checks.push('verified')},
      courseSelection:{openCartFromHome:async()=>{},cartIsEmpty:async()=>false,checkoutCart:async()=>{}},
      orderConfirmation:{manageAndSelect:async()=>[],withOrder:async(_,fn)=>fn(),launchUnpaid:async()=>{},exerciseOptions:async()=>checks.push('options'),
        inspectChannels:async()=>{checks.push('channels');return tc===first?['支付宝支付']:['微信支付'];}}};
    await agent.begin(tc,{});
    await runTools(tc.agentTools(app),{input:{course:'private-course'},beforeTool:s=>agent.before(s),afterTool:agent.complete});
    agent.end(tc.id,'通过');
  }
  assert.deepEqual(checks,['options','channels','verified','channels','options','verified']);
  assert.equal(starts[0].rules.length,0);assert.equal(starts[1].rules[0].observed,'alipay-only');
  assert.equal(starts[1].rules[0].source,first.id);
  assert.equal((await business.query({scope:'memory',keyword:'渠道'})).results.length,2);
  assert.equal(open().recall()[0].observed,'wechat-only');
  for(const overrides of [{account:'other'},{build:'new'},{revision:'r2'},{suite:'other'}])assert.deepEqual(open(overrides).recall(),[]);
});
test('5.4 resume skips finished cases, passes prior page and attempts without persisting raw controls',t=>{
  const {open,files}=fixture(t),m=open();m.start(cases);m.begin(first.id);m.end(first.id,'失败');m.begin(second.id);
  m.page({pageId:'orders',title:'private-title'});m.tool('read');m.attempt({surface:'web',page:'WEBVIEW_1'},'tap:raw-element','performed','private-page');
  const next=open();assert.throws(()=>next.start(cases),/中断/);assert.deepEqual(next.start(cases,true),[second]);
  next.begin(second.id);assert.equal(next.context().previous.page.id,'orders');assert.equal(next.context().attempts[0].op,'tap');
  assert.equal(next.context().finished[0].status,'失败');
  assert.doesNotMatch(readFileSync(files()[0],'utf8'),/WEBVIEW|private-|raw-element|fake-account/);
  writeFileSync(files()[0],'{}');assert.throws(()=>open().start(cases,true),/损坏/);
});
test('5.4 write fence is durable before dispatch and remains after success, timeout and handoff',async t=>{
  for(const mode of ['unknown','confirmed','handoff']){
    const {open}=fixture(t),m=open();m.start(cases);m.begin(first.id);
    const blocked=()=>assert.throws(()=>open().start(cases,true),/禁止重跑/);
    const ctx=executionContext(suite.id,m.write);
    if(mode==='handoff')m.tool('handoff',true);
    else {
      const operation=ctx.once('place-order',async()=>{blocked();if(mode==='unknown')throw Error('timeout');});
      if(mode==='unknown')await assert.rejects(operation,/timeout/);else await operation;
    }
    blocked();m.archive();assert.deepEqual(open().start(cases),cases);
  }
});
test('5.4 failed, unverified and unexpected evidence never promotes a rule',t=>{
  const {open}=fixture(t);
  for(const [status,verified,value] of [['失败',true,'wechat-only'],['通过',false,'wechat-only'],['通过',true,'invented']]){
    const m=open();m.start([first]);m.begin(first.id);m.complete('inspect-channels');if(verified)m.complete('verify-new-unpaid');
    m.end(first.id,status,{'inspect-channels':value});assert.deepEqual(open().recall(),[]);
  }
});

test('5.4 production runner survives process exit and runs only the interrupted case on resume',async t=>{
  const {spawnSync}=await import('node:child_process');
  const {tools}=fixture(t);
  writeFileSync(join(tools,'app.mjs'),`export function createApp(){return {prepareForBusinessTests:async()=>{}}}`);
  writeFileSync(join(tools,'suites.mjs'),`export const suites=[{id:'demo',title:'演示回归',cases:['first','second'].map(id=>({id,title:id,account:{phone:'fake',password:'dummy'},run:async()=>{
    console.log('RUN-'+id);
    if(id==='second'&&!process.env.IOS_AGENT_RESUME)process.exit(73);
  }}))}];`);
  writeFileSync(join(tools,'isolate.mjs'),`import {registerHooks} from 'node:module';
    registerHooks({load(url,ctx,next){const mod=next(url,ctx);if(url.endsWith('/agent/task-memory.mjs'))return {...mod,source:String(mod.source).replace("join(tools,'task-memory'", "join(process.env.HOME,'task-memory'")};return mod;}});`);
  const run=resume=>spawnSync(process.execPath,['--import','./tests/phase48/mock-host.mjs','--import',join(tools,'isolate.mjs'),'ios-ipa-smoke.mjs','--installed'],{encoding:'utf8',env:{PATH:process.env.PATH,HOME:tools,IOS_TEST_SUITE:'demo',IOS_CODEX_MODE:'agent',IOS_TEST_CASE_REPO:tools,IOS_SMOKE_REPORT_PATH:join(tools,'test.xml'),IOS_AGENT_RESUME:resume},timeout:15000});
  const interrupted=run('');assert.equal(interrupted.status,73,interrupted.stderr);assert.match(interrupted.stdout,/RUN-first/);
  const resumed=run('1');assert.equal(resumed.status,0,resumed.stderr);assert.match(resumed.stdout,/已结束 1 条/);assert.match(resumed.stdout,/RUN-second/);assert.doesNotMatch(resumed.stdout,/RUN-first|MOCK_SESSION_OPEN/);
});

test('5.4 previously unknown read-only page sequence is searchable without a registered rule',t=>{
  const {open}=fixture(t),store=open({rules:[]});store.start(cases);store.begin(first.id);
  for(const pageId of ['list','detail','confirm'])store.page({pageId,phase:'business',intent:pageId==='confirm'?'submit':'navigate'});
  store.end(first.id,'通过');
  const restored=open({rules:[]});assert.equal(restored.recall('list')[0].to,'detail');assert.deepEqual(restored.recall('confirm'),[]);
});

test('interactive interrupted task stays in menu: exit preserves, r resumes, new archives, writes stay fenced',async t=>{
  const {spawnSync}=await import('node:child_process');
  const {tools,files}=fixture(t);
  const report=join(tools,'report.xml');
  writeFileSync(join(tools,'app.mjs'),`export function createApp(){return {prepareForBusinessTests:async()=>console.log('LOGIN')}}`);
  writeFileSync(join(tools,'suites.mjs'),`export const suites=[{id:'demo',title:'模拟缴费',cases:[{id:'cart-from-home',title:'购物车',account:{phone:'fake',password:'dummy'},
    async run(){console.log('CART_START');if(process.env.INTERRUPT)process.exit(73);}}]}];`);
  // Do not open the real menu bridge or touch the operator's task history.
  writeFileSync(join(tools,'isolated.mjs'),`import {registerHooks} from 'node:module';
    registerHooks({load(url,ctx,next){
      if(url.endsWith('/ios-mcp-bridge.mjs'))return {format:'module',shortCircuit:true,source:'export async function lendDevice(){};export async function attachDevice(){}'};
      const mod=next(url,ctx);
      if(url.endsWith('/agent/task-memory.mjs'))return {...mod,source:String(mod.source).replace("join(tools,'task-memory'", "join(process.env.HOME,'task-memory'")};
      return mod;
    }});`);
  const run=(input,interrupt='')=>spawnSync(process.execPath,['--import','./tests/phase48/mock-host.mjs','--import',join(tools,'isolated.mjs'),'ios-ipa-smoke.mjs','--installed','--interactive'],{
    input,encoding:'utf8',env:{PATH:process.env.PATH,HOME:tools,IOS_CODEX_MODE:'agent',IOS_TEST_SUITE:'demo',IOS_TEST_CASE_REPO:tools,IOS_SMOKE_REPORT_PATH:report,INTERRUPT:interrupt},timeout:12000});
  assert.equal(run('\n','yes').status,73);
  const checkpoint=files().find(f=>f.endsWith('/task.json'));
  const prior=readFileSync(checkpoint,'utf8');
  const exit=run('\n0\n');assert.equal(exit.status,0,exit.stderr);
  assert.match(exit.stdout,/存在中断任务：cart-from-home/);assert.doesNotMatch(exit.stdout,/LOGIN|CART_START|MOCK_SESSION_OPEN/);
  assert.equal(readFileSync(checkpoint,'utf8'),prior);
  const resume=run('\nr\n0\n');assert.equal(resume.status,0,resume.stderr);
  assert.equal(resume.stdout.match(/CART_START/g)?.length,1);assert.match(resume.stdout,/任务恢复/);
  assert.match(readFileSync(report,'utf8'),/failures="0"/);
  assert.equal(run('1\n','yes').status,73);
  const {digest}=await import('../agent/device.mjs');
  const {data}=JSON.parse(readFileSync(checkpoint,'utf8'));data.active.writes={'place-order':'pending'};
  const protectedState=JSON.stringify({data,checksum:digest(data)});writeFileSync(checkpoint,protectedState);
  const blocked=run('\nr\n0\n');assert.equal(blocked.status,0,blocked.stderr);assert.match(blocked.stdout,/禁止重跑/);
  assert.doesNotMatch(blocked.stdout,/CART_START/);assert.equal(readFileSync(checkpoint,'utf8'),protectedState);
  const fresh=run('\nnew\n1\n0\n');assert.equal(fresh.status,0,fresh.stderr);
  assert.equal(fresh.stdout.match(/CART_START/g)?.length,1);assert.match(fresh.stdout,/旧断点已归档/);
  assert.equal(readFileSync(files().find(f=>f.includes('/interrupted-')),'utf8'),protectedState);
});
