import test from 'node:test';
import assert from 'node:assert/strict';
import { mkdtemp,readFile,rm } from 'node:fs/promises';
import { join } from 'node:path';
import { tmpdir } from 'node:os';
import { createTakeover } from '../agent/takeover.mjs';
import { digest,exclusiveDevice,recoveryDevice,safeScreen } from '../agent/device.mjs';
import { createRecovery } from '../ios-stall-recovery.mjs';
import { responsesDecision, sdkSession } from '../agent/provider.mjs';
import { layoutImage } from '../agent/layout.mjs';
import { spawn } from 'node:child_process';
import { createInterface } from 'node:readline';

async function fixture(t) {
  const caseRepo=await mkdtemp(join(tmpdir(),'phase4-'));
  t.after(()=>rm(caseRepo,{recursive:true,force:true}));
  const lease=exclusiveDevice();
  const f={time:0,step:0,applied:[],models:[],caseRepo,lease};
  f.setup=(options={})=>{
    f.step=0;
    const common={id:'hw-02',caseRepo,clock:()=>f.time,remaining:()=>30000};
    const observe=async()=>{
      const action=f.steps?.[f.step]??['next-intro','dismiss-intro','open-courses'][f.step];
      return {signature:digest(f.step),summary:{page:'learning',actions:action?[action]:[]},
        async execute(selected){lease.assertOwner();f.applied.push(selected);if(!f.stuck)f.step++;return true;}};
    };
    const takeover=createTakeover({...common,config:{key:'test'},observe,lease,log:()=>{},
      provider:()=>({async decide({summary}) {f.models.push(summary);return {action:summary.actions[0],tokens:7,provider:'responses'};},async close(){}}),...options});
    return {takeover,...common};
  };
  return f;
}
test('5s stall, three decisions, original assertion, then zero-token replay across runs',async t=>{
  const f=await fixture(t);
  for (const offline of [false,true]) {
    const run=await createRecovery({...f.setup({canUseModel:()=>!offline}),localFirst:true,probe:async()=>({actions:[],kind:'unknown-dialog'})});
    const guard=run.checkpoint('全部课程');
    f.time+=4999;await guard.stalled();assert.equal(f.step,0);
    f.time++;await guard.stalled({check:async()=>f.step===3});
    assert.equal(f.step,3);guard.passed();
    const report=await run.finish(false); // a different, subsequent business step failed
    assert.equal(report.calls,offline?0:3);assert.equal(report.tokens,offline?0:21);
    assert.equal(report.agent.restored,1);assert.equal(report.agent.replays,Number(offline));
    if (!offline) {
      const stored=JSON.parse(await readFile(join(f.caseRepo,report.agent.records[0].script)));
      assert.equal(stored.steps.length,3);assert.equal(f.models[2].previous.length,2);
      assert.doesNotMatch(JSON.stringify(stored),/全部课程|test|password/);
    }
  }
  assert.equal(f.models.length,3);
});
test('failed original check never promotes an agent decision, even when the page changed',async t=>{
  const f=await fixture(t);const {takeover}=f.setup();await takeover.checkpoint('course').recover();
  const report=await takeover.finish();assert.equal(report.restored,0);assert.equal(report.records[0].status,'unverified');
  assert.equal(report.records[0].script,undefined);
});
test('identical ineffective actions stop after two and cannot be saved',async t=>{
  const f=await fixture(t);f.stuck=true;const {takeover}=f.setup();const guard=takeover.checkpoint('intro');
  assert.equal(await guard.recover(),false);guard.passed();assert.equal(f.applied.length,2);
  assert.match((await takeover.finish()).records[0].reason,/连续两次/);assert.equal(f.lease.busy(),false);
});
test('model cannot issue a payment, submit or click arbitrary text',async t=>{
  const f=await fixture(t); const {takeover}=f.setup({provider:()=>({decide:async()=>({action:'submit-once',tokens:3}),close:async()=>{}})});
  const guard=takeover.checkpoint('intro');await guard.recover();assert.equal(f.applied.length,0);
  assert.match((await takeover.finish()).records[0].reason,/未授权/);
});
test('page drift between proposal and action invalidates the decision',async t=>{
  const f=await fixture(t);const {takeover}=f.setup({provider:()=>({decide:async()=>{f.step=3;return {action:'next-intro',tokens:6};},close:async()=>{}})});
  await takeover.checkpoint('intro').recover();assert.deepEqual(f.applied,[]);
});
test('five decisions maximum, two handoffs per case',async t=>{
  const f=await fixture(t);f.steps=Array(20).fill('next-intro');const {takeover}=f.setup();
  for(const step of ['first','second','third'])await takeover.checkpoint(step).recover();
  const report=await takeover.finish();assert.equal(report.attempts,2);assert.equal(report.calls,10);assert.equal(report.records[2].calls,0);
});
test('lease excludes concurrent script and agent commands and gets released on error',async()=>{
  const lease=exclusiveDevice();let release;
  const active=lease.borrow(async()=>{lease.assertOwner();await new Promise(done=>{release=done;});throw Error('synthetic');});
  assert.throws(()=>lease.assertOwner(),/控制权/);await assert.rejects(lease.borrow(async()=>{}),/已有/);
  release();await assert.rejects(active,/synthetic/);lease.assertOwner();
});
test('time budget checked before dispatch, provider errors release control and redact exceptions',async t=>{
  const f=await fixture(t);
  for(const throws of [false,true]) {
    const {takeover}=f.setup({provider:()=>({decide:async()=>{if(throws)throw Error('secret-key');f.time+=31000;return {action:'next-intro',tokens:5};},close:async()=>{}})});
    await takeover.checkpoint('timeout').recover();assert.equal(f.lease.busy(),false);assert.equal(f.applied.length,0);
    assert.doesNotMatch(JSON.stringify(await takeover.finish()),/secret-key/);
  }
});
test('blocked WebView uses WDA for diagnosis only and sends no taps',async()=>{
  const calls=[];
  const read=recoveryDevice({context:()=> 'WEBVIEW_3',session:()=> 's',uncertain:()=>true,tools:()=>({invoke:async name=>{
    calls.push(name);return {surface:'NATIVE_APP',elements:[{role:'Button',clickable:true,label:'学习'}]};}})});
  const observed=await read('learning');assert.equal(observed.summary.kind,'unconfirmed');assert.deepEqual(calls,['get_native_elements']);assert.equal(await observed.execute('open-learning'),false);
});
test('summary excludes UI text, credentials, duplicate targets, active permissions and business dialogs',()=>{
  const e=label=>({role:'Button',label,clickable:true,dialog:true});
  const screen=(...elements)=>safeScreen({surface:'WEBVIEW_123',page:'/learningIndex',elements},'courses');
  for (const danger of ['确认支付','提交作业','输入验证码','退出登录']) assert.equal(screen(e(danger),e('新功能'),e('下一步')).targets.size,0);
  assert.equal(screen(e('新功能'),e('下一步'),e('下一步')).targets.size,0);
  const data=screen(e('新功能 test-secret-123'),e('继续了解'));
  assert.deepEqual(data.summary.actions,['next-intro']);assert.doesNotMatch(JSON.stringify(data.summary),/test-secret/);
  const png=layoutImage([{x:12,y:13,width:120,height:31,label:'private'}]);assert.equal(png.readUInt32BE(0),0x89504e47);assert.equal(png.includes('private'),false);
});
test('responses gateway enforces HTTPS, request schema, history and token accounting',async()=>{
  const input={key:'key',model:'test',baseUrl:'https://gateway.example/v1',summary:{actions:['dismiss-intro'],previous:[]},
    fetchImpl:async (url,opts)=>{assert.equal(url,'https://gateway.example/v1/responses');assert.equal(opts.redirect,'error');
      assert.deepEqual(JSON.parse(opts.body).text.format.schema.properties.action.enum,['dismiss-intro','stop']);
      return {ok:true,json:async()=>({status:'completed',usage:{total_tokens:17},output:[{type:'message',content:[{type:'output_text',text:'{"action":"dismiss-intro"}'}]}]})};}};
  assert.equal((await responsesDecision(input)).tokens,17);await assert.rejects(responsesDecision({...input,baseUrl:'http://insecure'}));
});
test('SDK adapter exercises real MCP subprocess discovery, observe and proposal with fresh revision',async()=>{
  class FakeSDK {
    constructor(options){this.options=options;}
    startThread(){return {run:async()=>{
      const {command,args}=this.options.config.mcp_servers.ios_recovery;
      const child=spawn(command,args,{stdio:['pipe','pipe','ignore']});
      const lines=createInterface({input:child.stdout})[Symbol.asyncIterator]();let id=0;
      async function rpc(method,params){child.stdin.write(JSON.stringify({jsonrpc:'2.0',id:++id,method,params})+'\n');return JSON.parse((await lines.next()).value).result;}
      try {
        const tools=await rpc('tools/list');assert.equal(tools.tools.length,2);
        const seen=await rpc('tools/call',{name:'observe',arguments:{}});
        const {revision}=JSON.parse(seen.content[0].text);
        const act=rev=>rpc('tools/call',{name:'act',arguments:{revision:rev,action:'open-learning'}});
        assert.ok((await act(revision+1)).isError);assert.ok(!(await act(revision)).isError);
        return {usage:{input_tokens:2,output_tokens:3}};
      } finally {child.stdin.end();}
    }};}
  }
  const session=await sdkSession({Codex:FakeSDK,key:'mock',model:'test',baseUrl:'https://gateway.example/v1'});
  try {const result=await session.decide({summary:{actions:['open-learning']},signal:AbortSignal.timeout(5000)});assert.equal(result.action,'open-learning');assert.equal(result.tokens,5);} finally {await session.close();}
});

test('automatic mode falls back to the same Responses gateway when SDK cannot initialize', async()=>{
  const {decisionProvider}=await import('../agent/provider.mjs');
  class Missing { constructor(){throw Error('unavailable');} }
  let called=0;
  const provider=decisionProvider({mode:'auto',Codex:Missing,key:'mock',model:'test',baseUrl:'https://gateway.example/v1',
    fetchImpl:async url=>{called++;assert.equal(url,'https://gateway.example/v1/responses');return {ok:true,json:async()=>({status:'completed',output:[{type:'message',content:[{type:'output_text',text:'{"action":"open-learning"}'}]}]})};}});
  const input={signal:AbortSignal.timeout(3000),summary:{actions:['open-learning']}};
  try {assert.equal((await provider.decide(input)).retry,true);assert.equal(called,0);
    const result=await provider.decide(input);assert.equal(result.provider,'responses');assert.equal(called,1);
  } finally {await provider.close();}
});

test('local dismissal can reveal another guide and escalate only after the next stall',async t=>{
  const f=await fixture(t);let local=0;
  const run=await createRecovery({...f.setup(),localFirst:true,probe:async()=>({surface:'web',signature:'static',kind:'guide',guideType:'tutorial',actions:['dismiss-guide'],execute:async()=>{local++;return true;}})});
  const guard=run.checkpoint('全部课程');f.time=5100;await guard.stalled();f.time=5800;await guard.stalled();
  assert.equal(local,1);assert.equal(f.models.length,0);
  f.time=10600;await guard.stalled();assert.equal(f.models.length,0);
  f.time=11000;await guard.stalled();guard.passed();const summary=await run.finish(true);
  assert.equal(summary.calls,3);assert.equal(summary.agent.restored,1);
});

test('loading, normal progress and no safe controls do not spend any model budget', async t=>{
  const f=await fixture(t); const run=await createRecovery({...f.setup(),localFirst:true,probe:async()=>({actions:[],loading:true})});
  const guard=run.checkpoint('loading');for(let i=0;i<5;i++) {f.time+=4500;await guard.stalled({progress:i});}
  f.time+=5100;await guard.stalled({progress:4});assert.equal((await run.finish(true)).calls,0);
  f.step=0;const {takeover}=f.setup();f.step=3;await takeover.checkpoint('unavailable').recover();
  const report=await takeover.finish();assert.equal(report.attempts,0);assert.equal(report.calls,0);
});

test('a background document offers no local or model-driven recovery actions',async()=>{
  const {inspectWeb}=await import('../ios-stall-recovery.mjs');
  const inspect=Function('document',`return (${inspectWeb.toString()})`)({visibilityState:'hidden'});
  assert.deepEqual(inspect('',true).actions,[]);
  assert.equal(inspect('dismiss-guide',false,'old'),false);
  const state=safeScreen({surface:'WEBVIEW_2',blocked:true,elements:[{label:'学习',clickable:true,role:'Button'}]},'learning');
  assert.deepEqual(state.summary.actions,[]);
});
