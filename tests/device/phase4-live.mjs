import { faultRuntime } from '../../agent/fault-runtime.mjs';
import { createPageTiming } from '../../ios-page-timing.mjs';
import { runnerRecovery } from '../../agent/runner-recovery.mjs';
import { execFile } from 'node:child_process';
import { promisify } from 'node:util';
// Explicit live acceptance: overlays exist only in this WebView, are removed on exit, and never call business APIs.
import { wdaPort, bundleId, createDriver, wiredDevices, request } from '../../ios-device-session.mjs';
import { deviceTools } from '../../ios-mcp-device.mjs';
import { createRecovery, readRecoveryConfig, deviceProbe } from '../../ios-stall-recovery.mjs';
import { exclusiveDevice, recoveryDevice } from '../../agent/device.mjs';
import { createTakeover } from '../../agent/takeover.mjs';
import { createAfterClassHomework } from '../../学什么测试用例仓库/pages/after-class-homework.mjs';
import { resolveTarget } from '../../locator/hybrid.mjs';
import { dismissCaptureWarning } from '../../学什么测试用例仓库/pages/system-permissions.mjs';
import { setTimeout as delay } from 'node:timers/promises';
import { mkdir, rmdir, mkdtemp, writeFile } from 'node:fs/promises';
import { resolve,join } from 'node:path';
import assert from 'node:assert/strict';
const tools=resolve('.ios-smoke-tools'), lock=join(tools,'one-click.lock');
const sdk=process.argv.includes('--sdk');
if (sdk) assert.ok(process.argv.includes('--original'));
const replayArg=process.argv.indexOf('--replay-from');
const replayFrom=replayArg<0?null:process.argv[replayArg+1];
if(replayArg>=0){assert.ok(process.argv.includes('--original'));assert.match(replayFrom??'',/^phase4-live-[a-zA-Z0-9]+$/);}
const cfg=replayFrom?{}:await readRecoveryConfig(tools);
if(!replayFrom)assert.ok(cfg.key,'需要本地网关配置');
const devices=await wiredDevices();assert.equal(devices.length,1);
await mkdir(resolve('reports'),{recursive:true});
const folder=await mkdtemp(resolve('reports/phase4-live-'));
console.log('报告目录', folder);
const driver=createDriver(tools),lease=exclusiveDevice();
let session,context='NATIVE_APP',uncertain=false;
const req=async(method,path,body,timeout)=>{
  lease.assertOwner();
  const value=await request(method,`/session/${session}${path}`,body,timeout);
  if (path==='/context' && body) context=body.name;
  return value;
};
async function nativeRequest(route) {
  if(route!=='/source')throw Error('仅允许读取现场');
  const read=async path=>(await fetch(`http://127.0.0.1:${wdaPort}${path}`,{signal:AbortSignal.timeout(8000)})).json();
  const {sessionId}=await read('/status');
  return (await read(`/session/${sessionId}/source`)).value;
}
const js=script=>req('POST','/execute/sync',{script,args:[]});
const cleanup=`document.getElementById('gs-recovery-test')?.remove();`;
const overlay=cleanup+`
const root=document.createElement('div');root.id='gs-recovery-test';
root.style.cssText='position:fixed;inset:0;z-index:2147483647;background:white;padding:24vh 20vw;color:#222;';
document.body.append(root);
const show=(title,label,run)=>{
  root.replaceChildren();root.setAttribute('role','dialog');
  if(title==='请选择导航入口') root.removeAttribute('role');
  const text=document.createElement('h2');text.textContent=title;root.append(text);
  const button=document.createElement('button');button.style.cssText='display:block;width:200px;height:70px;background:#ed7800;color:white';button.textContent=label;
  button.onclick=run;root.append(button);
};
show('欢迎体验 · 本地导览','继续了解',()=>show('新手导览第二页','我明白了',()=>show('请选择导航入口','课程总览',()=>{
 root.textContent='用例目标已恢复';root.dataset.done='yes';
})));
`;
const reached=async()=>await js(`return document.getElementById('gs-recovery-test')?.dataset.done==='yes'`);
await mkdir(lock);
try {
  let api;
  const launch=async()=>{
    if(session) { await driver.stop(); session=undefined; }
    await promisify(execFile)('/usr/bin/xcrun',['devicectl','device','process','launch','--device',devices[0].hardwareProperties.udid,'--terminate-existing',bundleId,'--quiet'],{timeout:35000});
    session=await driver.start({deviceId:devices[0].hardwareProperties.udid});
    api=deviceTools({session,folder});
    context='NATIVE_APP';
    for(let n=0;n<12;n++) {
      const tree=await req('GET','/source',null,25000).catch(e=>{if(e.webdriverError==='stale element reference')return '';throw e;});
      if (await dismissCaptureWarning(tree,req))continue;
      if (/<XCUIElementTypeButton\b(?=[^>]*(?:name|label)="学习")(?=[^>]*visible="true")/.test(tree))return;
      await delay(500);
    }
    throw Error('启动后未进入学什么首页');
  };
  await launch();
  if(!process.argv.includes('--original')) {
    const links=(await api.invoke('get_native_elements',{filter:'学习'})).elements.filter(e=>e.clickable&&e.label==='学习'&&e.role==='Button');
    assert.equal(links.length,1);
    await api.invoke('click_element',{id:links[0].id});
    for(let n=0;n<12;n++) {
      const views=(await api.invoke('get_webviews')).webviews.filter(v=>/\/learningIndex\/?$/.test(v.url));
      if(views.length===1){await api.invoke('switch_context',{id:views[0].id});context=views[0].id;break;}
      await delay(500);
    }
    assert.notEqual(context,'NATIVE_APP','无法进入学习页 WebView');
  }
  const results=[];
  for(const offline of (process.argv.includes('--original')?[]:[false,true])) {
    await js(overlay);
    const id='phase4-guide';
    const takeover=createTakeover({id,caseRepo:folder,config:{...cfg,mode:'responses',image:!offline},lease,
      observe:recoveryDevice({session:()=>session,context:()=>context,folder,uncertain:()=>uncertain,timeout:()=>{uncertain=true;}}),
      info:()=>({currentPage:'learning',previousPage:'home',origin:'script'}),remaining:n=>n,canUseModel:()=>!offline});
    const recovery=await createRecovery({id,caseRepo:folder,key:offline?undefined:cfg.key,takeover,probe:deviceProbe({request:req,context:()=>context}),localFirst:true,remaining:n=>n});
    const guard=recovery.checkpoint('学习 / 等待全部课程');
    assert.equal(await reached(),false);
    await delay(5050);
    await guard.stalled({check:reached});
    const passed=await reached();if(passed)guard.passed();
    const report=await recovery.finish(passed);results.push(report);
    await writeFile(join(folder,'acceptance.json'),JSON.stringify(results,null,2));
    console.log('目标断言',passed,'决策',report.calls,'tokens',report.tokens,'回放',report.agent.replays);
    assert.ok(passed);assert.equal(report.agent.restored,1);assert.equal(report.agent.replays,Number(offline));
    if(offline)assert.equal(report.calls,0);
  }
  if (process.argv.includes('--original')) {
    for(const offline of (replayFrom?[true]:[false,true])) {
      const id=sdk?'phase4-sdk':'phase4-original';
      const timing=createPageTiming();
      const source=replayFrom?resolve('reports',replayFrom):folder;
      const recovery=await runnerRecovery({id,caseRepo:source,config:{...cfg,mode:sdk?'sdk':'responses'},offline,
        lease,timing,request:req,device:{session:()=>session,context:()=>context,folder,uncertain:()=>uncertain,timeout:()=>{uncertain=true;}},
        info:()=>({currentPage:'learning',previousPage:'home',origin:'script'})});
      const runtime=faultRuntime({request:req,nativeRequest,recovery:()=>recovery,
        mobile:(name,args,t)=>req('POST','/execute/sync',{script:`mobile: ${name}`,args:[args]},t)});
      const page=runtime.instrument(createAfterClassHomework({...runtime,now:timing.now,beginPage:timing.begin,
        locator:{resolve:resolveTarget,note:console.log},setStage(){}}));
      if(offline && !replayFrom)await launch();
      const learning=await page.openLearning();
      await js(overlay.slice(0,overlay.indexOf("show('欢迎体验"))+(sdk?
        `show('学习小助手 · 第 1 页','浏览余下说明',()=>show('学习小助手 · 末页','收起说明卡',()=>root.remove()));`:
        `show('欢迎体验 · 本地导览','继续了解',()=>show('新手导览第二页','我明白了',()=>root.remove()));`));
      const list=await page.openAllCourses(learning);
      const detail=await page.openCourse(list,'面授多作业_配置【1123-1】');
      const passed=detail.courseDetail===true;
      const report=await recovery.finish(passed);results.push(report);
      await writeFile(join(folder,'acceptance.json'),JSON.stringify(results,null,2));
      console.log('原用例已到达指定课程',passed,'决策',report.calls,'tokens',report.tokens,'回放',report.agent.replays);
      assert.ok(passed);assert.equal(report.agent.restored,1);assert.equal(report.agent.replays,Number(offline));
      if(offline) {assert.equal(report.calls,0);assert.equal(report.tokens,0);}
      if(sdk) {
        assert.equal(report.agent.records[0].actions.length,2);
        assert.equal(report.agent.records[0].status,'verified');
        assert.ok(report.agent.records[0].actions.every(a=>a.source===(offline?'replay':'sdk')));
      }
    }
  }
} finally {
  if(context!=='NATIVE_APP')await js(cleanup).catch(()=>{});
  try {await driver.stop(uncertain);} finally {await rmdir(lock);}
}
