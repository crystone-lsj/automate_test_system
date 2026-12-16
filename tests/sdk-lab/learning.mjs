// Isolated temporary iPad graph; real SDK, CLI, MCP, WDA, local model responses.
import { strict as assert } from 'node:assert';
import { mkdir,mkdtemp,writeFile } from 'node:fs/promises';
import { resolve,join } from 'node:path';
import { deviceTools } from '../../ios-mcp-device.mjs';
import { createPageTiming } from '../../ios-page-timing.mjs';
import { exclusiveDevice } from '../../agent/device.mjs';
import { faultRuntime } from '../../agent/fault-runtime.mjs';
import { runnerRecovery } from '../../agent/runner-recovery.mjs';
import { readLearned,derivedCases } from '../../agent/case-learning.mjs';
import { loadCodex } from '../../agent/sdk-runtime.mjs';
import { poll } from '../../学什么测试用例仓库/pages/poll.mjs';
import { loopback } from './loopback.mjs';
import { prepare } from './ipad.mjs';

await mkdir('reports',{recursive:true});
const folder=await mkdtemp(resolve('reports/learning-lab-'));
console.log('验收目录',folder);
const SDK=await loadCodex();
const tool=(name,args={})=>({code:`text((await tools.mcp__ios_device__${name}(${JSON.stringify(args)})).content[0].text)`});
const server=await loopback((data,i)=>{
  if(i===1)return tool('get_web_elements');
  if(i===2){
    const output=data.input.filter(m=>m.type.endsWith('call_output')).at(-1).output;
    const choice=JSON.parse(output.at(-1).text).elements.find(e=>e.label==='更多' && e.clickable);
    return tool('click_element',{id:choice.id});
  }
  return {text:'Continue searching locally.'};
});
class LocalSDK extends SDK {
  constructor(options){options.config.model_providers.test_gateway.base_url=server.url;super(options);}
}
const pages=[['首页',['更多',1],['打开借阅',3]],['工具箱',['打开记录',2],['返回',0]],['借阅历史',['返回',1]],['服务中心',['进入借阅',4]],['原检查已达成']];
const suite={id:'library',title:'图书借阅',cases:[{id:'books',title:'进入借阅'}]};
const reports=[];
let app;
try {
  app=await prepare({folder,heading:'图书借阅测试',labels:[],target:'',complete:'',onStage:console.log,navigationLab:true});
  for (const kind of ['explore','patch','branch']) {
    await app.js(`const root=document.getElementById(arguments[0]), pages=arguments[1];
      function show(i){root.dataset.current=i;root.replaceChildren();const [title,...buttons]=pages[i];
        const h=document.createElement('h2');h.textContent=title;root.append(h);
        for(const [text,next] of buttons){const button=document.createElement('button');button.textContent=text;
          button.style.cssText='display:block;background:#2961aa;color:white;padding:20px;margin-top:10px;width:100%';
          button.onclick=e=>{e.stopPropagation();show(next)};root.append(button);}}
      show(0);`,pages);
    const entries=await readLearned(folder);
    const branch=kind==='branch'?derivedCases(suite,entries)[0]?.learned:undefined;
    if(kind==='branch')assert.ok(branch);
    const lease=exclusiveDevice(),timing=createPageTiming();
    const state=()=>app.js('return Number(document.getElementById(arguments[0]).dataset.current)');
    const device={session:()=>app.session,context:()=>app.webview,folder,uncertain:()=>false,timeout(){},
      tools:options=>deviceTools({...options,isolatedRoot:app.root})};
    const recovery=runnerRecovery({id:'books',suite:suite.id,titles:[suite.title],entries,branch,caseRepo:folder,lease,timing,device,
      offline:kind!=='explore',config:{key:'synthetic',model:'gpt-6-sol',baseUrl:'https://offline.invalid/v1',Codex:LocalSDK}});
    const runtime=faultRuntime({request:async()=>{lease.assertOwner();return state();},recovery:()=>recovery});
    const wait=poll(runtime.request,timing.now,100);
    const run=async()=>wait(async()=>await runtime.request('GET','/source')===4,'等待借阅入口',kind==='explore'?1000:10000);
    try {
      if(branch)await runtime.runBranch(branch,run);else await run();
      assert.equal(await state(),branch?2:4);
    } finally {
      const report=await recovery.finish();reports.push({kind,report});
      await writeFile(join(folder,'result.json'),JSON.stringify({device:'iPad',model:'simulated',reports},null,2));
    }
    const agent=reports.at(-1).report.agent;
    assert.equal(agent.restored,1);assert.equal(agent.calls,kind==='explore'?1:0);
    assert.equal(agent.records[0].actions.length,kind==='explore'?6:2);
    if(kind==='explore')assert.equal(agent.learning.length,2);
    console.log('通过',kind);
  }
} finally {server.close();await app?.close();}
