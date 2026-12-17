// Real gateway and USB iPad, isolated temporary DOM. No checkout, account or homework writes.
import assert from 'node:assert/strict';
import {mkdir,mkdtemp,writeFile} from 'node:fs/promises';
import {resolve,join} from 'node:path';
import {prepare} from '../sdk-lab/ipad.mjs';
import {deviceTools} from '../../ios-mcp-device.mjs';
import {readRecoveryConfig} from '../../ios-stall-recovery.mjs';
import {createPageTiming} from '../../ios-page-timing.mjs';
import {exclusiveDevice} from '../../agent/device.mjs';
import {faultRuntime} from '../../agent/fault-runtime.mjs';
import {runMonitor} from '../../agent/run-monitor.mjs';
import {runnerRecovery} from '../../agent/runner-recovery.mjs';
import {poll} from '../../学什么测试用例仓库/pages/poll.mjs';
await mkdir('reports',{recursive:true});
const folder=await mkdtemp(resolve('reports/monitor-handoff-'));
console.log(folder);
const config=await readRecoveryConfig('.ios-smoke-tools');assert.ok(config.key);
const reports=[];
const app=await prepare({folder,heading:'测试服务台',labels:[],target:'',complete:'',navigationLab:true,onStage:console.log});
try{
  for(const offline of [false,true]){
    await app.js(`const root=document.getElementById(arguments[0]);
      const pages=[['我的书架',['活动公告',3],['借阅中心',1]],['读者服务',['我的借阅记录',2],['返回',0]],['借阅记录已显示'],['公告',['返回',0]]];
      function show(i){root.dataset.page=i;root.replaceChildren();const [title,...links]=pages[i];
        const h=document.createElement('h2');h.textContent=title;root.append(h);
        for(const [name,to] of links){const b=document.createElement('button');b.type='button';b.textContent=name;
          b.style.cssText='display:block;background:#2961aa;color:white;padding:16px;margin-top:12px;width:100%';
          b.onclick=e=>{e.stopPropagation();root.replaceChildren();root.setAttribute('aria-busy','true');
            const loading=document.createElement('div');loading.className='skeleton';loading.textContent='正在加载';root.append(loading);
            setTimeout(()=>{root.removeAttribute('aria-busy');show(to);},1100);};root.append(b);}}
      show(0);`);
    const lease=exclusiveDevice(),timing=createPageTiming(),monitor=runMonitor();
    const read=()=>app.js('return Number(document.getElementById(arguments[0]).dataset.page)');
    let uncertain=false;
    const device={folder,session:()=>app.session,context:()=>app.webview,uncertain:()=>uncertain,timeout:()=>{uncertain=true;},
      tools:opts=>{
        const api=deviceTools({...opts,isolatedRoot:app.root});
        return {...api,invoke:async(name,args)=>{
          if(!['get_web_elements','get_native_elements','click_element','get_webviews'].includes(name))throw Error('仅允许临时页面操作');
          if(name==='get_webviews')return {webviews:[{id:app.webview,url:'https://example.invalid/lab'}]};
          if(name==='get_native_elements'){
            const status=await api.invoke(name);return {surface:'NATIVE_APP',elements:[],total:0,blocked:status.blocked};
          }
          return api.invoke(name,args);
        }};
      }};
    const recovery=runnerRecovery({id:'library',suite:'library',caseRepo:folder,config:{...config,mode:'sdk',sdkMs:150000},
      device,lease,timing,offline,discoverOnSuccess:false,titles:['借阅记录'],info:()=>({activeStep:'read-loans',expected:'loans-visible',monitor:monitor.snapshot()})});
    const runtime=faultRuntime({request:async()=>{lease.assertOwner();return read();},recovery:()=>recovery});
    const wait=poll(runtime.request,timing.now,150);
    try{
      monitor.start({action:'open-shelf'});
      await wait(async()=>await runtime.request('GET','/source')===0,'打开书架');
      monitor.complete('open-shelf');monitor.start({action:'read-loans',expect:'loans-visible'});
      await wait(async()=>await runtime.request('GET','/source')===2,'等待我的借阅记录',900);
      monitor.complete('read-loans');assert.equal(await read(),2);
    }finally{
      const report=await recovery.finish();reports.push({offline,report});
      await writeFile(join(folder,'result.json'),JSON.stringify({device:'USB iPad',model:'gateway',fixture:'isolated',reports},null,2));
    }
    const {report}=reports.at(-1);assert.equal(report.agent.restored,1);assert.equal(report.calls,offline?0:1);
    assert.equal(report.agent.replays,Number(offline));assert.ok(report.agent.records[0].exploration.length>=2);
    console.log('通过',offline?'离线路径回放':'SDK 故障接管');
  }
}finally{await app.close();}
