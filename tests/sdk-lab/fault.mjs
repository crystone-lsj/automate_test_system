// Real SDK, CLI, stdio MCP, and deviceTools. The local model and WDA are deterministic.
import { strict as assert } from 'node:assert';
import { mkdtemp, mkdir, writeFile } from 'node:fs/promises';
import { resolve,join } from 'node:path';
import { bundleId } from '../../ios-device-session.mjs';
import { deviceTools } from '../../ios-mcp-device.mjs';
import { createPageTiming } from '../../ios-page-timing.mjs';
import { exclusiveDevice } from '../../agent/device.mjs';
import { faultRuntime } from '../../agent/fault-runtime.mjs';
import { runMonitor } from '../../agent/run-monitor.mjs';
import { runnerRecovery } from '../../agent/runner-recovery.mjs';
import { loadCodex } from '../../agent/sdk-runtime.mjs';
import { poll } from '../../学什么测试用例仓库/pages/poll.mjs';
import { loopback } from './loopback.mjs';

await mkdir('reports',{recursive:true});
const folder=await mkdtemp(resolve('reports/fault-lab-'));
const SDK=await loadCodex();
const tool=(name,args={})=>({code:`text((await tools.mcp__ios_device__${name}(${JSON.stringify(args)})).content[0].text)`});
const server=await loopback((data,i)=>{
  if (i===1 || i===3)return tool('get_native_elements');
  const output=data.input.filter(m=>m.type.endsWith('call_output')).at(-1).output;
  const value=JSON.parse(output.at(-1).text);
  if(i===2||i===4) {
    const label=i===2?'我的订单':'待付款';
    const item=value.elements.find(e=>e.label===label && e.clickable);
    assert.ok(item);assert.ok(!value.elements.some(e=>e.label==='立即支付' && e.clickable));
    return tool('click_element',{id:item.id});
  }
  assert.equal(value.goalReached,true);
  return {text:'OK'};
});
class LocalSDK extends SDK {
  constructor(options){options.config.model_providers.test_gateway.base_url=server.url;super(options);}
}
const reports=[];
try {
  for(const offline of [false,true]) {
    let index=0;
    const lease=exclusiveDevice(),timing=createPageTiming();
    const source=()=>[['我的订单'],['待付款','立即支付'],['我的订单','待付款','您还没有待付款订单']][index].map((label,i)=>
      `<XCUIElementTypeButton visible="true" enabled="true" label="${label}" x="10" y="${i*80}" width="120" height="40"/>`).join('');
    const wdaFetch=async(url,options)=>{
      lease.assertOwner();
      const data={value:{}};
      if (url.endsWith('/status'))data.sessionId='synthetic';
      else if(url.endsWith('/activeAppInfo'))data.value={bundleId};
      else if(url.endsWith('/source'))data.value=source();
      else if(url.endsWith('/tap')) {assert.equal(JSON.parse(options.body).y,20);index++;}
      else throw Error('unexpected request');
      return {ok:true,json:async()=>data};
    };
    const request=async()=>{lease.assertOwner();return source();};
    const device={session:()=> 'simulator',context:()=> 'NATIVE_APP',folder,uncertain:()=>false,timeout:()=>{},tools:opts=>deviceTools({...opts,wdaFetch})};
    const monitor=runMonitor();
    monitor.start({action:'check-account'});monitor.complete('check-account');
    monitor.start({action:'read-orders',expect:'pending-orders'});
    const recovery=await runnerRecovery({info:()=>({monitor:monitor.snapshot()}),discoverOnSuccess:false,id:offline?'second':'first',suite:'local',caseRepo:folder,lease,timing,device,request,offline,
      config:{key:'synthetic',model:'gpt-6-sol',baseUrl:'https://offline.invalid/v1',Codex:LocalSDK}});
    const runtime=faultRuntime({request,recovery:()=>recovery});
    const result=await poll(runtime.request,Date.now,5)(async()=> (await runtime.request('GET','/source')).includes('还没有') && [],'未识别待支付列表或空态',5);
    assert.deepEqual(result,[]);assert.equal(index,2);
    const report=await recovery.finish(true);reports.push(report);
    assert.equal(report.agent.restored,1);assert.equal(report.calls,offline?0:1);
    assert.equal(report.agent.replays,Number(offline));
    const record=report.agent.records[0];
    assert.equal(record.monitor.current.action,'read-orders');
    assert.equal(record.exploration.length,2);
  }
  await writeFile(join(folder,'result.json'),JSON.stringify({model:'local-simulated',device:'simulated',reports},null,2));
  console.log('PASS SDK/CLI → MCP → 原检查 → 跨用例离线回放',folder);
} finally {server.close();}
