import test from 'node:test';
import assert from 'node:assert/strict';
import {mkdtemp,rm} from 'node:fs/promises';
import {join} from 'node:path';
import {tmpdir} from 'node:os';
import {runMonitor} from '../agent/run-monitor.mjs';
import {runnerRecovery} from '../agent/runner-recovery.mjs';
import {faultRuntime} from '../agent/fault-runtime.mjs';
import {exclusiveDevice} from '../agent/device.mjs';
import {createPageTiming} from '../ios-page-timing.mjs';
import {poll} from '../学什么测试用例仓库/pages/poll.mjs';
import {suiteAgent} from '../agent/suite-agent.mjs';
import {aiScheduler} from '../agent/ai-scheduler.mjs';

test('terminal exception sends business, script and device failures to the same incident handoff',async()=>{
  const reasons=[];
  const recovery=runnerRecovery({id:'sample',suite:'demo',caseRepo:tmpdir(),config:{mode:'sdk'},
    lease:exclusiveDevice(),timing:createPageTiming(),device:{uncertain:()=>false},
    diagnose:async item=>{reasons.push(item.reason);return 'INSUFFICIENT_EVIDENCE';}});
  for(const error of [Object.assign(Error('断言失败'),{code:'ERR_ASSERTION'}),
    new TypeError('脚本错误'),Object.assign(Error('设备会话丢失'),{webdriverError:'invalid session id'})]){
    assert.equal(await recovery.exception(error),false);
  }
  assert.deepEqual(reasons,['assertion','script','session-lost']);
});

test('an unwound read assertion retains its original script predicate for later page verification',async()=>{
  let matches=false;
  const error=Object.assign(Error('目标页面未出现'),{code:'ERR_ASSERTION'});
  const runtime=faultRuntime({request:async()=>matches,context:()=>({stepId:'target',intent:'observe'}),
    recovery:()=>({fault:()=>{},handled:()=>false}),onException:async()=>false});
  const probe=async()=>{await runtime.request('GET','/source');return matches;};
  await assert.rejects(runtime.request.attempt('目标页面',async()=>{await probe();throw error;},probe),e=>e===error);
  assert.equal(await runtime.readProbe(error)(),false);
  matches=true;
  assert.equal(await runtime.readProbe(error)(),true);
});

test('monitor records only bounded metadata, never field values, paths or account IDs',()=>{
  const m=runMonitor();
  m.start({action:'prepare',remaining:['prepare','check'],fixture:'sensitive'});
  m.complete('prepare','empty-orders');m.page({pageId:'orders',title:'private'});
  m.start({action:'check',expect:'list'});
  for(let i=0;i<60;i++)m.command('POST','/element/secret/value',12,false);
  const handoff=m.snapshot({'place-order':'confirmed','12345678901':'unknown'});
  assert.equal(handoff.commands,60);assert.equal(handoff.recent.length,12);
  assert.deepEqual(handoff.completed,['prepare']);assert.deepEqual(handoff.remaining,['check']);
  assert.deepEqual(handoff.writes,[{action:'place-order',status:'confirmed'}]);
  assert.doesNotMatch(JSON.stringify(handoff),/secret|sensitive|private|12345678901/);
});

test('local monitor hands a suspended checkpoint to one MCP session; backtracking resumes the original JS continuation',async t=>{
  const caseRepo=await mkdtemp(join(tmpdir(),'monitor-'));t.after(()=>rm(caseRepo,{recursive:true,force:true}));
  const lease=exclusiveDevice(),monitor=runMonitor(),scheduler=aiScheduler(),moves=[];
  const leader=suiteAgent({suite:{id:'demo'},scheduler,proactive:false,exploration:true,connect:assert.fail});
  await leader.begin({id:'read',title:'课程列表'},{startup:true});
  const pages=[[['图书馆',1],['实验中心',2]],[['返回',0]],[['星空社',3]],[]];
  let index=0,loading=0,opened=0,continued=0;
  const device={session:()=>1,context:()=> 'NATIVE_APP',uncertain:()=>false,timeout:assert.fail,settle:async()=>{},tools:()=>({
    async invoke(name,args){
      lease.assertOwner();
      if(name==='get_native_elements'){
        const elements=pages[index].map(([label],id)=>({id:String(id),role:'Link',label,clickable:true}));
        return {surface:'NATIVE_APP',elements,total:elements.length,loading:loading-->0};
      }
      assert.equal(name,'click_element');const [label,next]=pages[index][+args.id];moves.push(label);index=next;loading=2;return {};
    }
  })};
  const recovery=runnerRecovery({suite:'demo',id:'read',caseRepo,lease,device,scheduler,timing:createPageTiming(),config:{mode:'sdk',key:'test'},
    discoverOnSuccess:false,onTransition:leader.transition,info:()=>({monitor:monitor.snapshot(),activeStep:'open-list'}),
    connect:async({device})=>({close:async()=>{},async run({goal,verify}){
      opened++;assert.match(goal,/prepare/);assert.match(goal,/open-list/);assert.equal(continued,0);
      for(const label of ['图书馆','返回','实验中心','星空社']){
        const data=await device.call('get_native_elements');
        const entry=data.elements.find(e=>e.clickable && e.label===label);
        const result=await device.call('click_element',{id:entry.id});assert.ok(!result.error);
      }
      return {verified:await verify(),tokens:15};
    }})});
  const runtime=faultRuntime({request:async()=>index,context:()=>({stepId:'list'}),recovery:()=>recovery});
  monitor.start({action:'prepare'});monitor.complete('prepare');
  const wait=poll(runtime.request,Date.now,1);
  await wait(async()=>await runtime.request('GET','/source')===0,'ready');assert.equal(opened,0);
  monitor.start({action:'open-list',expect:'list'});
  const result=await wait(async()=>await runtime.request('GET','/source')===3 && 'reached','等待列表',1);
  continued++;assert.equal(result,'reached');assert.equal(opened,1);assert.equal(continued,1);assert.equal(lease.busy(),false);
  assert.deepEqual(moves,['图书馆','返回','实验中心','星空社']);
  const {agent}=await recovery.finish();assert.equal(agent.restored,1);
  assert.equal(agent.records[0].exploration.length,4);assert.equal(leader.coverage().edges.length,4);
});

test('one read-only diagnosis for an assertion with no device mutation or secondary provider',async()=>{
  let diagnoses=0;
  const recovery=runnerRecovery({id:'test',suite:'test',caseRepo:tmpdir(),config:{mode:'sdk',key:'test'},lease:exclusiveDevice(),timing:createPageTiming(),
    device:{session:()=>1,context:()=> 'NATIVE_APP',uncertain:()=>false,tools:()=>({invoke:async name=>{
      assert.equal(name,'get_native_elements');return {surface:'NATIVE_APP',elements:[],total:0};
    }})},connect:assert.fail,diagnose:async()=>{diagnoses++;return 'INSUFFICIENT_EVIDENCE';}});
  const error=Object.assign(Error('mismatch'),{code:'ERR_ASSERTION'});
  await recovery.exception(error);await recovery.exception(error);
  assert.equal(diagnoses,1);const {agent}=await recovery.finish();assert.equal(agent.records.length,0);assert.equal(agent.calls,0);
});

test('native navigation carries the exact target through takeover and resumes on destination evidence only',async t=>{
  const caseRepo=await mkdtemp(join(tmpdir(),'navigation-'));t.after(()=>rm(caseRepo,{recursive:true,force:true}));
  const lease=exclusiveDevice();
  let clicked=false,verified=0;
  const device={session:()=>1,context:()=> 'NATIVE_APP',uncertain:()=>false,timeout:assert.fail,tools:()=>({
    async invoke(){return {surface:'NATIVE_APP',total:1,elements:[{role:'StaticText',id:'icon',label:'美育',clickable:true}]};}
  })};
  const direct={async run(reason,{owned,detail,probe}){
    lease.assertOwner();
    assert.equal(reason,'fault');assert.equal(owned,true);
    assert.equal(detail.navigation.text,'美育');assert.equal(detail.navigation.title,'一年级美育');
    assert.equal(await probe(),false);
    clicked=true;
    assert.equal(await probe(true),true);
    return {actions:[{action:'click_element'}],goalReached:true};
  }};
  const recovery=runnerRecovery({suite:'demo',id:'icons',caseRepo,lease,device,timing:createPageTiming(),
    discoverOnSuccess:false,config:{mode:'sdk',key:'test',direct},connect:assert.fail});
  const runtime=faultRuntime({request:async()=>clicked,context:()=>({stepId:'icons'}),recovery:()=>recovery});
  const target={surface:'native',text:'美育',navigation:{area:'首页金刚位',title:'一年级美育',destination:'H5课程列表'}};
  const read=async({destinationOnly}={})=>{
    const active=await runtime.request('GET','/source');
    if(active && destinationOnly){verified++;return {navigated:true};}
    if(active)return {element:'stale'};
  };
  const value=await runtime.request.attempt('进入美育',async()=>{
    await read();
    throw runtime.request.confirmedFailure(Object.assign(Error('miss'),{code:'UI_WAIT_TIMEOUT'}));
  },read,target);
  assert.deepEqual(value,{navigated:true});assert.equal(verified,1);
  assert.equal(lease.busy(),false);await recovery.finish();
});
