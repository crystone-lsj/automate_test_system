import test from 'node:test';
import assert from 'node:assert/strict';
import {once} from 'node:events';
import {spawn} from 'node:child_process';
import {createInterface} from 'node:readline';
import {mkdtemp,rm,writeFile} from 'node:fs/promises';
import {tmpdir} from 'node:os';
import {join} from 'node:path';
import {pathToFileURL} from 'node:url';
import {exclusiveDevice} from '../agent/device.mjs';
import {continuousSession} from '../agent/continuous-session.mjs';
import {startDirectService} from '../agent/direct-service.mjs';
import {directHandoff,needsHandoff} from '../agent/direct-handoff.mjs';
import {aiScheduler} from '../agent/ai-scheduler.mjs';
import {faultRuntime} from '../agent/fault-runtime.mjs';
import {directDevice} from '../agent/direct-device.mjs';

const control=(label,id=label)=>({id,label,role:'Button',clickable:true});
test('successful reads, fresh pages, terminal results and failed restores cannot trigger handoff',async()=>{
  for(const why of ['unknown-page','new-entry'])assert.equal(needsHandoff(why),false);
  for(const failure of ['restore','handoff','script','assertion','session-lost'])assert.equal(needsHandoff('incident',{failure}),false);
  for(const status of ['PASS','FAIL'])assert.equal(needsHandoff('assertion',{check:{status}}),false);
  assert.ok(needsHandoff('assertion',{check:{status:'UNKNOWN'}}));
  let reads=0;
  const runtime=faultRuntime({request:async()=>++reads,context:()=>({stepId:'unexpected',intent:'observe'}),
    recovery:()=>({fault:assert.fail,discoverOnSuccess:false,discoverDirect:assert.fail})});
  const read=()=>runtime.request('GET','/source');
  assert.equal(await runtime.request.attempt('ok',read,read),1);assert.equal(reads,1);
});
test('direct channel allows shopping and order navigation, fences mutations and stops on no progress',async()=>{
  const controls=['订单详情','买课','购买课程','去结算','取消订单','立即付款','确认下单','提交作业','删除'].map(s=>control(s));
  const mutations=[];
  const agent=directDevice({initialContext:'NATIVE_APP',deadline:Date.now()+15000},()=>({invoke:async(name,args)=>{
    if(name==='get_native_elements')return {surface:'NATIVE_APP',total:controls.length,elements:controls};
    mutations.push(args.id);return {};
  }}));
  await agent.start();
  for(const [i,el] of controls.entries()){
    const frame=await agent.call('get_native_elements');assert.equal(frame.elements[i].clickable,i<4);
    const result=await agent.call('click_element',{id:el.id});assert.equal(!!result.error,i>=4);
  }
  assert.equal(mutations.length,4);
  await agent.call('scroll_page',{direction:'down'});
  assert.ok((await agent.call('scroll_page',{direction:'down'})).error);
  await agent.finish();assert.ok((await agent.call('get_native_elements')).error);
});

test('one SDK thread across planning, direct MCP exploration and recovery with no runner act relay',async t=>{
  const folder=await mkdtemp(join(tmpdir(),'direct-test-'));t.after(()=>rm(folder,{recursive:true,force:true}));
  const entry=join(folder,'isolated.mjs');
  // Substitute only the physical HTTP transport within the actual worker.
  await writeFile(entry,`let detail=false;
    const xml=label=>'<XCUIElementTypeButton visible="true" label="'+label+'" x="12" y="50" width="90" height="42"/>';
    globalThis.fetch=async(url,opts)=>{
      let value;
      if(url.endsWith('/wda/activeAppInfo'))value={bundleId:'com.student.learnwhat'};
      else if(url.endsWith('/status'))return {ok:true,json:async()=>({sessionId:'fake'})};
      else if(url.endsWith('/source'))value=detail?xml('返回')+xml('立即付款'):xml('订单详情');
      else if(url.endsWith('/wda/tap')){detail=!detail;value={};}
      else throw Error('unexpected transport');
      return {ok:true,json:async()=>({value})};
    };
    await import(${JSON.stringify(new URL('../agent/direct-service.mjs',import.meta.url).href)});`);
  const lease=exclusiveDevice(),events=[],calls=[];let starts=0;
  class SDK{
    constructor({config}){this.settings=config.mcp_servers.ios_recovery;}
    startThread(options){starts++;return this.session(options);}
    resumeThread(id,options){assert.equal(id,'same-session');return this.session(options);}
    session(options){return {id:'same-session',run:async prompt=>{
      calls.push(options.modelReasoningEffort);
      const {command,args}=this.settings;
      const proc=spawn(command,args,{stdio:['pipe','pipe','inherit']});
      const lines=createInterface({input:proc.stdout})[Symbol.asyncIterator]();let id=0;
      async function tool(name,args={}){
        proc.stdin.write(JSON.stringify({jsonrpc:'2.0',id:++id,method:'tools/call',params:{name,arguments:args}})+'\n');
        const {result}=JSON.parse((await lines.next()).value);
        return JSON.parse(result.content[0].text);
      }
      try{
        if(prompt.includes('own the live device')){
          assert.ok(lease.busy());
          const first=await tool('get_native_elements');assert.equal(first.elements[0].label,'订单详情');
          const detail=await tool('click_element',{id:first.elements[0].id});
          assert.equal(detail.executed,'click_element');
          if(calls.length===4){
            assert.equal(detail.goalReached,true);assert.equal((await tool('go_back')).done,true);
            return {usage:{input_tokens:10,output_tokens:2},finalResponse:'已恢复'};
          }
          assert.equal(detail.observeAgain,false);assert.equal(detail.elements[0].label,'返回');
          assert.equal(detail.elements[1].clickable,false);
          assert.ok((await tool('compare_evidence',{text:'返回'})).counts.includes(1));
          assert.equal((await tool('go_back')).atOrigin,true);
        }else{
          const {revision}=await tool('observe');assert.ok((await tool('act',{revision,action:'continue'})).accepted);
          assert.ok((await tool('get_native_elements')).error);
        }
        return {usage:{input_tokens:12,output_tokens:3},finalResponse:'完成'};
      }finally{proc.stdin.end();await once(proc,'exit');}
    }};}
  }
  const shared=continuousSession({key:'fake',baseUrl:'https://mock.invalid',model:'mock',Codex:SDK});
  t.after(()=>shared.close());
  const client=await shared.connect();
  const plan=()=>client.decide({summary:{phase:'suite',actions:['continue']},planning:true,signal:AbortSignal.timeout(9000)});
  await plan();
  const direct=directHandoff({shared,device:{session:()=> 'mock',context:()=> 'NATIVE_APP',info:()=>({}),folder,uncertain:()=>false,timeout:assert.fail,foreground:async()=>true},lease,
    enabled:()=>true,context:()=>({caseId:'cart',stepId:'orders'}),log(){},record:r=>events.push(r),scheduler:aiScheduler(),timing:{exclude:fn=>fn()},start:config=>startDirectService(config,pathToFileURL(entry))});
  for(const reason of ['incident','assertion','fault']){
    let probes=0;
    const result=await direct.run(reason,{detail:{failure:'locator',check:{status:'UNKNOWN'}},
      probe:reason==='fault'?async()=>{lease.assertOwner();return ++probes===2;}:undefined});
    assert.ok(result,JSON.stringify(events));assert.equal(result.actions.length,reason==='fault'?1:2);
    assert.equal(result.goalReached,reason==='fault');assert.ok(!lease.busy());
  }
  await plan();assert.equal(starts,1);assert.deepEqual(calls,['low','high','high','low','low']);
  assert.doesNotMatch(JSON.stringify(events),/sessionId|\.sock|fake/);
});

test('an interrupted model releases control and a failed restore cannot trigger another handoff',async()=>{
  const lease=exclusiveDevice(),records=[];let closed=0;
  const handoff=directHandoff({lease,enabled:()=>true,context:()=>({caseId:'x'}),scheduler:aiScheduler(),
    device:{session:()=>1,foreground:async()=>true,uncertain:()=>false,context:()=>null,info:()=>({})},
    shared:{connect:async()=>({direct:async()=>{throw Error('model timeout');}})},
    timing:{exclude:fn=>fn()},record:r=>records.push(r),log(){},start:async()=>({endpoint:{},close:async()=>{
      closed++;return {actions:[{action:'click_element'}],restored:false};
    }})});
  await handoff.run('fault');
  assert.equal(await handoff.run('incident',{detail:{failure:'restore'}}),undefined);
  assert.equal(records[0].status,'interrupted');assert.equal(closed,1);assert.equal(lease.busy(),false);
});

test('a command timeout revokes control and never retries a write',async()=>{
  let writes=0;
  const d=directDevice({deadline:Date.now()+3000},()=>({invoke:async name=>{
    if(name==='get_native_elements')return {surface:'NATIVE_APP',total:1,elements:[control('订单详情')]};
    writes++;throw Error('timeout');
  }}));
  await d.start();await d.call('get_native_elements');
  assert.ok((await d.call('click_element',{id:'订单详情'})).error);
  assert.ok((await d.call('go_back')).error);assert.equal(writes,1);
  const result=await d.finish();assert.ok(result.uncertain);assert.ok(!result.restored);
});

test('protected stages cannot start a handoff or borrow a second owner',async()=>{
  const lease=exclusiveDevice();let enabled=false;
  const d=directHandoff({lease,enabled:()=>enabled,context:assert.fail,shared:{connect:assert.fail}});
  assert.equal(await d.run('fault'),undefined);enabled=true;
  await lease.borrow(async()=>assert.equal(await d.run('fault'),undefined));
});

test('production CLI continues after new UI and only hands off the blocked checkpoint with its next operation',async t=>{
  const {execFile}=await import('node:child_process');
  const {promisify}=await import('node:util');
  const {readFile}=await import('node:fs/promises');
  const exec=promisify(execFile);
  const dir=await mkdtemp(join(tmpdir(),'direct-cli-'));t.after(()=>rm(dir,{recursive:true,force:true}));
  const file=join(dir,'suite.xml'),html=join(dir,'index.html');
  await writeFile(join(dir,'suites.mjs'),`export const suites=[{id:'demo',title:'演示',cases:[{id:'explore',title:'自主导航',run:async app=>app.check(),agentTools:app=>[{action:'snapshot-unpaid',instruction:'进入待付款',expect:'pending-orders-before',run:()=>app.check()},{action:'select-home-cart',expect:'course-in-cart',run:async()=>{}}]}]}];`);
  await writeFile(join(dir,'app.mjs'),`export function createApp({request,beginPage}){
    return {prepareForBusinessTests:async()=>{},async check(){
      beginPage('未知页面',{pageId:'new-surface'});
      const read=async()=>{await request('GET','/source');return true;};
      await request.attempt('发现新页面',read,read);
      globalThis.more=true;
      await request.attempt('发现新入口',read,read);
      const target=async()=>{await request('GET','/source');return globalThis.recovered;};
      await request.attempt('核对详情',async()=>{await target();throw Object.assign(Error('无法定位'),{code:'UI_MISMATCH'})},target);
      console.log('SCRIPT_RESUMED');
    }};}`);
  const mock=join(dir,'mock.mjs');
  await writeFile(mock,`import {registerHooks} from 'node:module';
    const backend=globalThis.mockHost,oldRequest=backend.request;
    backend.request=async (method,path,...args)=>{
      if(path.endsWith('/source'))return '<XCUIElementTypeApplication visible="true" width="420" height="900"/><XCUIElementTypeButton visible="true" label="科学花园" x="10" y="10" width="110" height="50"/>'+(globalThis.more?'<XCUIElementTypeLink visible="true" label="进入新课程" x="10" y="70" width="110" height="50"/>':'');
      return oldRequest(method,path,...args);
    };
    backend.sdkSession=async()=>{
      console.log('DIRECT_THREAD');return {close(){},async runDevice({endpoint,goal}){
        if(!endpoint)throw Error('no direct channel');
        const plan=JSON.parse(goal.split(' 只补齐')[0]);
        if(plan.reason!=='fault'||plan.nextOperation?.action!=='snapshot-unpaid'||plan.nextOperation.instruction!=='进入待付款'||
          plan.followingStep?.action!=='select-home-cart'||plan.nextOperation.expected!=='pending-orders-before')throw Error('wrong checkpoint');
        globalThis.recovered=true;console.log('DIRECT_FAULT');
        return {tokens:2};
      }};
    };
    registerHooks({load(url,context,next){if(url.endsWith('/agent/direct-service.mjs'))return {format:'module',shortCircuit:true,
      source:'export async function startDirectService(){return {endpoint:{isolated:true},close:async()=>({restored:true,actions:[{action:"go_back"}]})}}'};
      return next(url,context);}});`);
  const {stdout}=await exec(process.execPath,['--import','./tests/phase48/mock-host.mjs','--import',mock,'ios-ipa-smoke.mjs','--installed'],
    {env:{PATH:process.env.PATH,HOME:dir,IOS_TEST_CASE_REPO:dir,IOS_SMOKE_REPORT_PATH:file,IOS_TEST_SUITE:'demo',IOS_AGENT_VISION:'0',IOS_CODEX_MODE:'agent'},timeout:15000});
  assert.equal(stdout.match(/DIRECT_THREAD/g)?.length,1);assert.match(stdout,/SCRIPT_RESUMED/);
  await exec('python3',['ios-report.py',file,html,'mock','0']);
  const output=await readFile(html,'utf8');
  assert.equal(stdout.match(/DIRECT_FAULT/g)?.length,1);
  assert.match(output,/当前待恢复操作 · 进入待付款/);assert.match(output,/恢复后脚本步骤 · select-home-cart/);
  assert.match(output,/主 Agent 直控 · fault/);assert.doesNotMatch(output,/unknown-page|new-entry|主 Agent 直控 · incident/);
});

test('a late successful check exits before SDK connection or device service creation',async()=>{
  const lease=exclusiveDevice();
  const handoff=directHandoff({lease,enabled:()=>true,context:()=>({caseId:'delayed'}),device:{uncertain:()=>false,foreground:async()=>true},
    shared:{connect:assert.fail},start:assert.fail,timing:{exclude:run=>run()}});
  const result=await handoff.run('fault',{probe:async()=>true});
  assert.equal(result.goalReached,true);assert.equal(lease.busy(),false);
});

test('real cart plan separates the blocked baseline from the subsequent shopping-cart operation',async()=>{
  const {runMonitor}=await import('../agent/run-monitor.mjs');
  const {runTools}=await import('../agent/suite-agent.mjs');
  const {default:suite}=await import('../学什么测试用例仓库/cases/parent-payment.mjs');
  const monitor=runMonitor();
  const app={pendingPayment:{snapshot:async()=>{
    const s=monitor.snapshot();
    assert.equal(s.nextOperation.action,'snapshot-unpaid');
    assert.match(s.nextOperation.instruction,/从「我的」进入「待付款」/);
    assert.equal(s.nextOperation.expected,'pending-orders-before');
    assert.equal(s.followingStep.action,'select-home-cart');
    assert.match(s.followingStep.instruction,/选课首页购物车/);
    throw Error('fixture stop');
  }}};
  await assert.rejects(runTools(suite.cases[0].agentTools(app),{
    beforeTool:async step=>{monitor.start(step.options[0]);return step.action;},afterTool:assert.fail,
  }),/fixture stop/);
});
