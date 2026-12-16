// This test only navigates from the empty orders page to the course list. It never adds or orders.
import assert from 'node:assert/strict';
import { mkdir, mkdtemp, writeFile } from 'node:fs/promises';
import { join,resolve } from 'node:path';
import { setTimeout as delay } from 'node:timers/promises';
import { attachDevice } from '../../ios-mcp-bridge.mjs';
import { wdaPort,bundleId } from '../../ios-device-session.mjs';
import { deviceTools } from '../../ios-mcp-device.mjs';
import { readRecoveryConfig } from '../../ios-stall-recovery.mjs';
import { runnerRecovery } from '../../agent/runner-recovery.mjs';
import { faultRuntime } from '../../agent/fault-runtime.mjs';
import { createPageTiming } from '../../ios-page-timing.mjs';
import { exclusiveDevice } from '../../agent/device.mjs';
import { localVision } from '../../locator/vision.mjs';
import { createPendingPayment } from '../../学什么测试用例仓库/pages/pending-payment.mjs';

const tools=resolve('.ios-smoke-tools');
await mkdir('reports',{recursive:true});
const folder=await mkdtemp(resolve('reports/empty-orders-'));
console.log('验收目录',folder);
const lease=exclusiveDevice();
const config=await readRecoveryConfig(tools);
const bridge=await attachDevice(tools);
try {
  const wda=async path=>{
    const response=await fetch(`http://127.0.0.1:${wdaPort}${path}`,{signal:AbortSignal.timeout(10000)});
    const data=await response.json();assert.ok(response.ok&&!data.value?.error);return data;
  };
  const {sessionId}=await wda('/status');assert.ok(sessionId);
  const active=async()=> (await wda('/wda/activeAppInfo')).value;
  const call=async(method,path)=>{
    lease.assertOwner();assert.equal(method,'GET');assert.equal(path,'/source');
    assert.equal((await active()).bundleId,bundleId);
    return (await wda(`/session/${encodeURIComponent(sessionId)}/source`)).value;
  };
  const restart=()=>bridge.invoke('launch_app',{restart:true});
  const mobile=async name=>{
    lease.assertOwner();
    if(name==='activeAppInfo')return active();
    if(name==='getContexts')return (await bridge.invoke('get_webviews')).webviews;
    if(name==='terminateApp')return; // the bridge performs both operations together
    if(name==='launchApp')return restart();
    throw Error('unexpected operation');
  };
  let uncertain=false;
  const device={session:()=> 'borrowed-native',context:()=> 'NATIVE_APP',folder,uncertain:()=>uncertain,timeout:()=>{uncertain=true;},
    tools:options=>deviceTools({...options,call:async()=>{throw Error('native actions only');}})};
  const api=device.tools({agentOnly:true,folder});
  const find=async label=>{
    assert.ok(['我的','待付款','待支付'].includes(label));
    for(let i=0;i<6;i++) {
      const state=await api.invoke('get_native_elements');assert.ok(!state.blocked);
      const matches=state.elements.filter(el=>el.label===label && el.clickable);
      const buttons=matches.filter(el=>el.role==='Button');
      if(buttons.length===1)return buttons[0].id;
      if(matches.length===1)return matches[0].id;
      await delay(500);
    }
    throw Error(`未找到唯一的${label}`);
  };
  const command=id=>api.invoke('click_element',{id});
  const openMyTab=async()=>{await command(await find('我的'));};
  const reports=[];
  assert.equal((await active()).bundleId,bundleId);
  await restart();
  for(const offline of [false,true]){
    const timing=createPageTiming();
    const recovery=runnerRecovery({id:offline?'offline':'online',suite:'parent-payment',caseRepo:folder,lease,timing,config:{...config,mode:'sdk'},offline,device});
    const runtime=faultRuntime({request:call,mobile,recovery:()=>recovery});
    const recognize=localVision({tools,work:folder,note:console.log,screenshot:async()=> (await wda('/screenshot')).value});
    const page=createPendingPayment({...runtime,now:timing.now,beginPage:timing.begin,recognize,note:console.log,openMyTab,find,command});
    try {assert.deepEqual(await page.snapshot(),[]);}
    finally {
      const result=await recovery.finish();reports.push(result);
      await writeFile(join(folder,'result.json'),JSON.stringify(reports,null,2),{mode:0o600});
      console.log('回合',result.calls,'tokens',result.tokens,'恢复',result.agent.restored,'回放',result.agent.replays);
    }
    const agent=reports.at(-1).agent;
    assert.equal(agent.restored,1);assert.equal(agent.replays,Number(offline));
    assert.equal(agent.records[0].actions[0].target,'去选课');
    assert.equal(agent.records[0].actions.length,1);
    assert.equal(agent.records[0].status,'verified');
    if(!offline)await restart();
  }
} finally {await bridge.close();}
