import test from 'node:test';
import assert from 'node:assert/strict';
import { mkdtemp,rm } from 'node:fs/promises';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import { createTakeover } from '../agent/takeover.mjs';
import { runnerRecovery } from '../agent/runner-recovery.mjs';
import { createPageTiming } from '../ios-page-timing.mjs';
import { exclusiveDevice } from '../agent/device.mjs';
import { createAfterClassHomework } from '../学什么测试用例仓库/pages/after-class-homework.mjs';

async function fixture(t,overrides={}) {
  const caseRepo=await mkdtemp(join(tmpdir(),'exception-'));
  t.after(()=>rm(caseRepo,{recursive:true,force:true}));
  const lease=exclusiveDevice(),events=[],requests=[];
  const takeover=createTakeover({caseRepo,id:'hw-03',config:{mode:'sdk',key:'test'},lease,remaining:n=>n,log:()=>{},
    info:()=>({activeStep:'watch-video',expected:'private-123',currentPage:'learning'}),
    observe:async(_,options)=>{
      lease.assertOwner();events.push(options.readOnly?'wda':'observe');
      return {summary:{surface:'web',page:'learning',kind:'navigation',actions:[],controls:3},execute:async()=>{events.push('write');}};
    },provider:()=>({async decide(input){events.push('diagnose');requests.push(input);return {action:'business-mismatch',tokens:27};},async close(){events.push('close');}}),
    ...overrides});
  const capture=async()=>{events.push('capture');return {screenshot:'evidence/failure-2.png'};};
  return {caseRepo,lease,events,requests,takeover,capture};
}

test('business rejection captures evidence before read-only diagnosis and cannot replay a submission',async t=>{
  const {takeover,capture,events,requests}=await fixture(t);
  const error=Object.assign(Error('13800138000 https://private.example'),{code:'HW_TOPIC_UNRECOGNIZED'});
  for(let i=0;i<2;i++)assert.equal(await takeover.exception(error,{capture,check:()=>true,reveal:()=>events.push('tap')}),false);
  assert.deepEqual(events,['capture','observe','diagnose','close']);
  assert.equal(requests[0].diagnosis,true);assert.equal(requests[0].summary.expected,'wrong-answer');
  assert.doesNotMatch(JSON.stringify(requests),/13800138000|private|failure-2|click_element|open-learning/);
  const report=await takeover.finish();assert.equal(report.calls,1);assert.equal(report.tokens,27);
  assert.equal(report.restored,0);assert.equal(report.diagnostics[0].finding,'business-mismatch');
  assert.equal(report.diagnostics[0].status,'failed');assert.equal(report.diagnostics[0].screenshot,'evidence/failure-2.png');
});

test('unknown driver outcome uses WDA only. Startup and invalid sessions do not contact the model',async t=>{
  const {takeover,capture,events}=await fixture(t,{uncertain:()=>true});
  await takeover.exception(Error('timeout'),{capture,kind:'video-end',reveal:()=>events.push('tap'),check:()=>true});
  await takeover.exception(Error(),{capture,startup:true});
  await takeover.exception(Object.assign(Error(),{webdriverError:'invalid session id'}),{capture});
  assert.deepEqual(events,['capture','wda','capture','capture']);
  assert.equal((await takeover.finish()).diagnostics[0].finding,'driver');
});

test('read-only diagnostics share the model budget, respect offline mode, never turn an assertion into success',async t=>{
  const {takeover}=await fixture(t);
  for(let i=0;i<3;i++)assert.equal(await takeover.exception(Object.assign(Error(),{code:'ERR_ASSERTION'})),false);
  const report=await takeover.finish();assert.equal(report.attempts,2);assert.equal(report.tokens,54);
  assert.match(report.diagnostics[2].skip,/次数/);
  const f=await fixture(t,{canUseModel:()=>false});await f.takeover.exception(Error());
  assert.equal((await f.takeover.finish()).calls,0);
});

test('diagnostic failures preserve the original outcome, release the lease and do not leak the exception',async t=>{
  const f=await fixture(t,{provider:()=>({decide:async()=>{throw Error('private-service-url');},async close(){}})});
  assert.equal(await f.takeover.exception(Error('secret-message')),false);f.lease.assertOwner();
  const report=await f.takeover.finish();assert.equal(report.unknownUsage,1);
  assert.doesNotMatch(JSON.stringify(report),/private-service-url|secret-message/);
});

const xml=(role,label,x=0,width=30,height=20)=>`<XCUIElementType${role} visible="true" enabled="true" name="${label}" label="${label}" x="${x}" y="0" width="${width}" height="${height}"/>`;
const app=xml('Application','学什么',0,1024,768);
const player=time=>app+ xml('Button','播放速度')+xml('StaticText',time,40)+xml('StaticText','02:43',900);
for(const scenario of ['hidden','left-player','different-clock'])test(`original HW-02 end assertion: ${scenario}`,async t=>{
  const {caseRepo}=await fixture(t);
  const lease=exclusiveDevice(),timing=createPageTiming(),events=[];
  const recovery=await runnerRecovery({id:'hw-02',caseRepo,lease,timing,config:{mode:'sdk',key:'dummy'},offline:true,
    device:{uncertain:()=>false,context:()=> 'NATIVE_APP',session:()=> 'mock',tools:()=>({invoke:async()=>({surface:'NATIVE_APP',elements:[],total:0})})}});
  const frames=[player('02:42'),player('02:43')];let tapped=false;
  const page=createAfterClassHomework({now:timing.now,setStage(){},
    locator:{exception:(error,opts)=>recovery.exception(error,{...opts,capture:async()=>{events.push('capture');}})},
    request:async()=>frames.shift()??(tapped?player(scenario==='different-clock'?'00:01':'02:43'):app+(scenario==='left-player'?xml('Button','拍照上传'):'')),
    mobile:async cmd=>{lease.assertOwner();events.push(cmd);tapped=true;}});
  if(scenario==='hidden') await page.playVideo({timeoutSeconds:10});
  else await assert.rejects(page.playVideo({timeoutSeconds:10}),/视频到片尾后/);
  const report=await recovery.finish(scenario==='hidden');
  assert.equal(report.calls,0);assert.equal(report.agent.diagnostics[0].status,scenario==='hidden'?'recovered':'failed');
  assert.deepEqual(events,scenario==='left-player'?['capture']:['capture','tap']);
});

test('locked devices are reported explicitly without starting diagnosis tools',async t=>{
  const f=await fixture(t);
  await f.takeover.exception(Error('BSErrorCodeDescription=Locked'),{startup:true,capture:f.capture});
  const report=await f.takeover.finish();assert.equal(report.diagnostics[0].reason,'device-locked');
  assert.deepEqual(f.events,['capture']);assert.equal(report.calls,0);
});

// Geometry and accessibility traits observed on the iPad at 02:42 / 02:43.
const nearEnd=({selected=true,thumb=991,failed=false}={})=>app+
  '<XCUIElementTypeButton visible="true" name="播放速度" x="1054" y="760" width="56" height="56"/>'+
  `<XCUIElementTypeButton visible="true" name="after class pause button" traits="${selected?'Selected, ':''}Button" x="9" y="766" width="44" height="44"/>`+
  '<XCUIElementTypeStaticText visible="true" label="02:42" x="57" y="762" width="52" height="52"/>'+
  `<XCUIElementTypeButton visible="true" enabled="false" x="${thumb}" y="782" width="13" height="12"/>`+
  '<XCUIElementTypeStaticText visible="true" label="02:43" x="999" y="762" width="51" height="52"/>'+
  (failed?xml('StaticText','播放失败，请退出重进'):'');

test('HW-02 allows a manual jump and rechecks a truncated end time without touching the playing surface',async()=>{
  const frames=[player('00:02'),nearEnd({selected:false}),nearEnd(),nearEnd()];
  const notes=[];
  const page=createAfterClassHomework({setStage(){},locator:{note:n=>notes.push(n)},request:async()=>frames.shift(),mobile:async()=>assert.fail('must not tap')});
  await page.playVideo({timeoutSeconds:6});
  assert.equal(frames.length,0);assert.match(notes[0],/进度跳变/);assert.match(notes.at(-1),/162\/163/);
});
for(const scenario of [{selected:false},{thumb:984},{failed:true}]) test(`HW-02 refuses an unconfirmed final second ${JSON.stringify(scenario)}`,async()=>{
  let index=0;const page=createAfterClassHomework({setStage(){},request:async()=>index++?nearEnd(scenario):player('00:20'),mobile:async()=>assert.fail('unexpected tap')});
  await assert.rejects(page.playVideo({timeoutSeconds:0.15}),/未观察到视频自然到达片尾/);
});
