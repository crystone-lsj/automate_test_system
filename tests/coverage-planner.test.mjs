import test from 'node:test';
import assert from 'node:assert/strict';
import {suiteAgent} from '../agent/suite-agent.mjs';
import {aiScheduler} from '../agent/ai-scheduler.mjs';
import {composeFrame,applyVisual} from '../agent/visual-frame.mjs';
import {faultRuntime} from '../agent/fault-runtime.mjs';

// No destination catalogue, entry word list, app-specific CSS or stored path.
const pages={root:['星河动态','远航舱','立即付款','提交作业','公告'],other:[],catalog:['月光实验室'],detail:[]};
const node=(type,label,x,y,w,h)=>`<XCUIElementType${type} visible="true" x="${x}" y="${y}" width="${w}" height="${h}" label="${label}"/>`;
const app=node('Application','模拟',0,0,500,900),back=node('Button','返回',10,20,60,40);
const row=(label,i)=>({label,role:'link',clickable:true,x:100,y:50+i*100,width:180,height:60});
async function fixture(choices){
  const f={history:['root'],moves:[],turns:[],revision:0};
  const business={memoryRules:[{action:'stock',values:['empty','available'],text:'检查库存'}],
    begin:()=>({goal:'为学生寻找实验课',acceptance:['核实实验内容']}),step(){}};
  f.agent=suiteAgent({suite:{id:'demo'},business,scheduler:aiScheduler(),log:()=>{},connect:async()=>({async decide({summary}){
    f.turns.push(structuredClone(summary));
    if(summary.phase!=='coverage')return {action:summary.actions[0]};
    return {action:choices.shift()??'continue-script'};
  }})});
  await f.agent.begin({id:'demo-case',title:'探索课堂'},{});
  function read(){
    const page=f.history.at(-1);
    const tree=app+(page==='root'?'':back)+node('WebView','',0,100,500,800);
    return composeFrame(tree,{page:`/${page}`,key:page,width:500,height:800,rows:pages[page].map(row)},'WEBVIEW_'+f.revision);
  }
  f.nav={async inspect(){
    const {signature,surface,state,page,controls}=read();
    return {signature,summary:{surface,page,state,controls},actions:[...controls.filter(c=>c.allowed).map(c=>`tap:${c.id}`),...(f.history.length>1?['back']:[])]};
  },async operate(action,signature){
    const frame=read();assert.equal(frame.signature,signature);f.moves.push(action);
    if(f.stale)return false;
    return applyVisual({async visual(op,key,index){
      if(op==='nativeTap'){if(!f.wrongBack)f.history.pop();}
      else f.history.push(key==='root'?(index===0?'other':'catalog'):'detail');
      f.revision++;return true;
    }},frame,action==='back'?'tap:0':action);
  }};
  return f;
}
test('5.5 unfamiliar links, dead end, new path, verified multi-level return and pending gaps',async()=>{
  const f=await fixture(['visit:0','return','visit:1','visit:1','propose:1','return']);
  assert.equal(await f.agent.before({action:'test'},f.nav),'test');
  const report=f.agent.coverage();
  assert.deepEqual(f.moves,['tap:0','back','tap:1','tap:1','back','back']);
  assert.equal(report.restored,3);assert.deepEqual(f.history,['root']);
  assert.equal(report.scenarios[0].requirement,'核实实验内容');
  assert.deepEqual(report.scenarios[0].path,['远航舱','月光实验室']);
  assert.equal(report.scenarios[0].status,'CANDIDATE');assert.equal(report.edges.length,6);
  assert.deepEqual(report.gaps.map(g=>g.entry),['公告']);
  assert.doesNotMatch(JSON.stringify(report),/WEBVIEW_|立即付款|提交作业/);
  assert.ok(!f.turns.filter(t=>t.phase==='coverage')[2].actions.includes('visit:0'));
});
test('5.5 changing data updates exploration and suite decisions without marking a missing variant tested',async()=>{
  const f=await fixture(['visit:0','return','continue-script','visit:0','return']);
  await f.agent.before({action:'check'},f.nav);f.agent.complete('stock','empty');
  await f.agent.before({action:'check'},f.nav);
  assert.deepEqual(f.moves,['tap:0','back','tap:0','back']);
  assert.deepEqual(f.agent.coverage().unobserved.map(v=>v.value),['available']);
  f.agent.end('demo-case','通过');await f.agent.select([{id:'a'},{id:'b'}]);
  assert.deepEqual(f.turns.at(-1).coverage.observations.stock,['empty']);
});
test('5.5 stale action not repeated, writes and barriers skip discovery',async()=>{
  const f=await fixture(['visit:0']);f.stale=true;
  await f.agent.before({action:'check'},f.nav);assert.equal(f.agent.coverage().edges[0].result,'stale');
  const count=f.turns.filter(t=>t.phase==='coverage').length;
  await f.agent.before({action:'write',barrier:true},f.nav);
  await f.agent.before({action:'check'},{...f.nav,ledger:()=>({submit:'unknown'})});
  assert.equal(f.turns.filter(t=>t.phase==='coverage').length,count);assert.deepEqual(f.moves,['tap:0']);
});
test('5.5 failed restoration never dispatches a script or another blind back',async()=>{
  const f=await fixture(['visit:0','return']);f.wrongBack=true;
  await assert.rejects(f.agent.before({action:'read'},f.nav),{code:'RESTORE_FAILED'});
  assert.deepEqual(f.moves,['tap:0','back']);assert.ok(!f.turns.some(t=>t.phase==='plan'));
});
test('5.5 interrupted model decision unwinds before propagating the stop',async()=>{
  const f=await fixture(['visit:0','stop']);
  await assert.rejects(f.agent.before({action:'read'},f.nav),{code:'IOS_CODEX_BLOCKED'});
  assert.deepEqual(f.history,['root']);
});
test('5.5 settled read enters coverage without old discovery and preserves the empty result',async()=>{
  const f=await fixture(['visit:1','propose:0']);
  const recovery={choose:assert.fail,fault:assert.fail,handled:()=>false,planCoverage:(step,state)=>f.agent.explore({...f.nav,step,state})};
  const runtime=faultRuntime({context:()=>({stepId:'unknown'}),request:async()=>'',recovery:()=>recovery});
  const result=await runtime.request.attempt('read',async()=>{
    await runtime.request('GET','/source');return {status:'MATCHED',value:[],state:'empty',resetAfterRead:true};
  },()=>{});
  assert.deepEqual(result,[]);assert.equal(f.agent.coverage().scenarios[0].precondition.data.state,'empty');
  assert.deepEqual(f.moves,['tap:1','back']);
});

test('5.5 production runner discovers a previously unnamed native link and renders the HTML scenario',async t=>{
  const {mkdtemp,writeFile,readFile,rm}=await import('node:fs/promises');
  const {tmpdir}=await import('node:os');
  const {join}=await import('node:path');
  const {execFile}=await import('node:child_process');
  const exec=(await import('node:util')).promisify(execFile);
  const dir=await mkdtemp(join(tmpdir(),'coverage-'));t.after(()=>rm(dir,{recursive:true,force:true}));
  const xml=join(dir,'test.xml'),html=join(dir,'index.html');
  await writeFile(join(dir,'app.mjs'),`export function createApp(){return {prepareForBusinessTests:async()=>{}}}`);
  await writeFile(join(dir,'suites.mjs'),`export const suites=[{id:'demo',title:'校园活动',cases:[{id:'visit',title:'核对实验活动',run:async()=>{if(globalThis.away)throw Error('not restored');}}]}];`);
  await writeFile(join(dir,'device.mjs'),`const original=globalThis.fetch;
    globalThis.fetch=async(url,...args)=>{
      if(url.endsWith('/source'))return {ok:true,json:async()=>({value:globalThis.away?${JSON.stringify(app+back)}:${JSON.stringify(app+node('Link','科学花园',40,80,200,100))}})};
      if(url.endsWith('/wda/tap')){globalThis.away=!globalThis.away;return {ok:true,json:async()=>({})};}
      return original(url,...args);
    };
    globalThis.mockHost.sdkSession=async()=>({close(){},async decide({summary}){
      return {action:summary.phase==='coverage'&&globalThis.away?'propose:0':summary.actions[0],tokens:1};
    }});`);
  await exec(process.execPath,['--import','./tests/phase48/mock-host.mjs','--import',join(dir,'device.mjs'),'ios-ipa-smoke.mjs','--installed'],{env:{HOME:dir,PATH:process.env.PATH,IOS_AGENT_VISION:'0',IOS_CODEX_MODE:'agent',IOS_AGENT_PROACTIVE:'1',IOS_TEST_SUITE:'demo',IOS_TEST_CASE_REPO:dir,IOS_SMOKE_REPORT_PATH:xml},timeout:15000});
  await exec('python3',['ios-report.py',xml,html,'模拟模型 + 模拟设备','0']);
  assert.match(await readFile(html,'utf8'),/候选场景 · 科学花园 · 核对实验活动/);
});

test('5.5 root can dispatch a ready script after return in the same decision, never from a child',async()=>{
  const f=await fixture(['visit:0','return','script:check']);
  assert.equal(await f.agent.before({action:'check'},f.nav),'check');
  assert.deepEqual(f.history,['root']);
  assert.ok(!f.turns.some(t=>t.phase==='plan'));
  assert.ok(!f.turns.find(t=>t.coverage?.path?.length).actions.some(a=>a.startsWith('script:')));
});

test('a successful order snapshot bypasses proactive coverage in the default runner policy',async()=>{
  const request=faultRuntime({
    request:async()=>'<XCUIElementTypeApplication/>',context:()=>({stepId:'pending-orders'}),
    recovery:()=>({fault:assert.fail,discoverOnSuccess:false,planCoverage:assert.fail,choose:assert.fail}),
  }).request;
  const snapshot=await request.attempt('read orders',async()=>{
    await request('GET','/source');
    return {status:'MATCHED',state:'empty',value:[],resetAfterRead:true};
  },assert.fail);
  assert.deepEqual(snapshot,[]);
});
