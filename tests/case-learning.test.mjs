import test from 'node:test';
import assert from 'node:assert/strict';
import {mkdtemp,rm,writeFile,readFile} from 'node:fs/promises';
import {join} from 'node:path';
import {tmpdir} from 'node:os';
import {runnerRecovery} from '../agent/runner-recovery.mjs';
import {faultRuntime} from '../agent/fault-runtime.mjs';
import {readLearned,derivedCases} from '../agent/case-learning.mjs';
import {exclusiveDevice} from '../agent/device.mjs';
import {createPageTiming} from '../ios-page-timing.mjs';
import {poll} from '../学什么测试用例仓库/pages/poll.mjs';

async function setup(t,suiteName='library') {
  const repo=await mkdtemp(join(tmpdir(),'learning-'));
  t.after(()=>rm(repo,{recursive:true,force:true}));
  const f={repo,screen:0,turns:0,continued:0,taps:[],pages:[
    [['更多',1],['打开借阅',3],['购买',99]],
    [['打开记录',2],['返回',0]],
    [['返回',1]],
    [['进入借阅',4]],
    [],
  ],headings:['首页','工具箱','借阅历史','服务中心','原检查已达成']};
  const lease=exclusiveDevice();let revision=0;
  const device={session:()=> 'fake',context:()=> 'NATIVE_APP',uncertain:()=>false,timeout(){},settle:async()=>{},
    tools:()=>({invoke:async(name,args)=>{
      lease.assertOwner();
      if(name==='get_native_elements') {
        const items=f.pages[f.screen];
        const elements=items.map(([label],i)=>({role:'Button',label,id:`id-${revision}-${i}`,clickable:true}));
        elements.push({role:'NavigationBar',label:f.headings[f.screen],clickable:false,id:`id-${revision}-title`});
        revision++;return {total:elements.length,elements,surface:'NATIVE_APP',page:'NATIVE_APP'};
      }
      assert.equal(name,'click_element');const [label,to]=f.pages[f.screen][Number(args.id.split('-').at(-1))];
      assert.notEqual(to,99);f.taps.push(label);f.screen=to;return {};
    }})};
  const connect=async({device})=>({close:async()=>{},async run({goal,verify}){
    f.turns++;assert.match(goal,/借阅/);
    const data=await device.call('get_native_elements');
    await device.call('click_element',{id:data.elements[0].id});
    return {tokens:23,verified:await verify()};
  }});
  const source={id:'view',title:'图书借阅',run:async app=>{await app.read();f.continued++;}};
  f.suite={id:suiteName,title:'图书借阅',cases:[source]};
  f.start=async(branch,offline=false)=>{
    const entries=await readLearned(repo);
    const recovery=runnerRecovery({id:branch?`learned-${branch.key}`:source.id,caseRepo:repo,suite:suiteName,entries,branch,
      titles:[f.suite.title],config:{key:'fake'},lease,timing:createPageTiming(),device,connect,offline});
    const runtime=faultRuntime({recovery:()=>recovery,request:async(_,path)=>{assert.equal(path,'/source');return f.screen;}});
    const wait=poll(runtime.request,Date.now,1);
    const app=runtime.instrument({async read(){return wait(async()=>await runtime.request('GET','/source')===4 && 'original','等待原目标',f.timeout??2);}});
    return {recovery,runtime,app,run:()=>source.run(app)};
  };
  return f;
}

test('graph search saves related branch, eliminates detour from patch, replays both independently',async t=>{
  const f=await setup(t);const first=await f.start();await first.run();
  assert.deepEqual(f.taps,['更多','打开记录','返回','返回','打开借阅','进入借阅']);
  const {agent}=await first.recovery.finish();assert.equal(agent.restored,1);
  const entries=await readLearned(f.repo);assert.equal(entries.length,2);
  const patch=entries.find(e=>e.kind==='patch');assert.equal(patch.steps.length,2);
  const [branch]=derivedCases(f.suite,entries);assert.equal(branch.learned.expect.topic,'借阅');assert.equal(branch.learned.steps.length,2);
  assert.equal(derivedCases({...f.suite,id:'other'},entries).length,0);
  assert.doesNotMatch(JSON.stringify(entries),/购买|id-\d|借阅历史|打开记录/);
  f.screen=0;f.taps=[];f.timeout=10000;
  const next=await f.start(null,true);await next.run();assert.deepEqual(f.taps,['打开借阅','进入借阅']);
  assert.equal((await next.recovery.finish()).agent.records[0].goal,'patch');
  f.screen=0;f.taps=[];
  const independent=await f.start(branch.learned,true);
  await independent.runtime.runBranch(branch.learned,independent.run);
  assert.deepEqual(f.taps,['更多','打开记录']);assert.equal(f.screen,2);assert.equal(f.continued,2);
  assert.equal(f.turns,1);assert.equal((await independent.recovery.finish()).agent.replays,1);
  f.screen=4;f.taps=[];await next.run();assert.deepEqual(f.taps,[]);
});

test('unrelated destinations produce no branch, and unsuccessful exploration never patches the original',async t=>{
  const f=await setup(t,'other');f.headings[2]='天气预报';f.pages[3]=[];
  const first=await f.start();await assert.rejects(first.run(),/等待原目标/);assert.equal(f.continued,0);
  assert.deepEqual(await readLearned(f.repo),[]);
});

test('standalone navigation refuses side effects and returns failure if the destination drifts',async t=>{
  const f=await setup(t);await (await f.start()).run();const [branch]=derivedCases(f.suite,await readLearned(f.repo));
  const testRun=await f.start(branch.learned,true);
  await assert.rejects(testRun.runtime.runBranch(branch.learned,()=>testRun.runtime.request('POST','/actions',{})),/停止执行/);
  f.screen=0;f.headings[2]='其他页面';
  await assert.rejects(testRun.runtime.runBranch(branch.learned,testRun.run),/复核/);
  assert.equal(f.continued,1);
  const file=join(f.repo,'cases/learned/ios',`branch-${branch.learned.key}.json`);
  const data=JSON.parse(await readFile(file,'utf8'));data.steps[0].action='arbitrary-script';
  await writeFile(file,JSON.stringify(data));
  assert.equal(derivedCases(f.suite,await readLearned(f.repo,()=>{})).length,0);
});

test('native to WebView paths resolve a new context id by route and reject ambiguous views',async()=>{
  const {sdkRecoveryDevice}=await import('../agent/sdk-recovery.mjs');
  let id='WEBVIEW_1',opened=false,ambiguous=false;
  const native='NATIVE_APP';let current=native;
  const make=sdkRecoveryDevice({context:()=>native,session:()=> 'session',uncertain:()=>false,timeout(){},settle:async()=>{},tools:()=>({
    async invoke(name,args){
      if(name==='get_native_elements')return {surface:native,elements:[{label:'起点',role:'Button',clickable:true,id:'n'}]};
      if(name==='get_webviews')return {webviews:[id,...(ambiguous?['WEBVIEW_3']:[])].map(id=>({id,url:'https://example.invalid/course?private=1'}))};
      if(name==='switch_context'){current=args.id;return {context:current};}
      if(name==='get_web_elements')return {surface:current,page:'/course',elements:[{label:opened?'课程记录':'浏览课程',role:'button',clickable:true,id:'w'}]};
      if(name==='click_element'){assert.equal(current,id);opened=true;return {};}
      throw Error(name);
    }
  })});
  const host=()=>make({goal:'fault',budget:()=>60000,record:{actions:[]},terms:['课程'],faultLabel:'等待课程'});
  const first=host();await first.device.call('get_webviews');await first.device.call('switch_context',{id});
  await first.device.call('get_web_elements');await first.device.call('click_element',{id:'w'});
  const steps=first.steps();assert.equal(steps.length,2);assert.doesNotMatch(JSON.stringify(steps),/WEBVIEW|example|private/);
  await first.restore();assert.equal(current,native);
  id='WEBVIEW_2';opened=false;const second=host();assert.ok(await second.replay(steps));assert.ok(opened);await second.restore();
  ambiguous=true;opened=false;await assert.rejects(host().replay(steps),/ambiguous/);assert.equal(opened,false);
});
