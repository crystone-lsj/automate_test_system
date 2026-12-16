// Real production planner, MCP proposal adapter, WDA and WebView. This lab
// presents random image-only links on a temporary page with no checkout code.
import {randomInt} from 'node:crypto';
import {mkdir,mkdtemp,writeFile} from 'node:fs/promises';
import {resolve,join} from 'node:path';
import assert from 'node:assert/strict';
import {prepare} from '../sdk-lab/ipad.mjs';
import {deviceTools} from '../../ios-mcp-device.mjs';
import {planningDevice} from '../../agent/planning-device.mjs';
import {exclusiveDevice} from '../../agent/device.mjs';
import {suiteAgent} from '../../agent/suite-agent.mjs';
import {imageFilter} from '../../agent/visual-image.mjs';
import {aiScheduler} from '../../agent/ai-scheduler.mjs';
import {readRecoveryConfig} from '../../ios-stall-recovery.mjs';
await mkdir('reports',{recursive:true});
const folder=await mkdtemp(resolve('reports/visual-navigation-')),tools=resolve('.ios-smoke-tools');
console.log('5.2 真机验收',folder);
const config=await readRecoveryConfig(tools);
const app=await prepare({folder,heading:'视觉导航',labels:[],target:'',complete:'',navigationLab:true,onStage:console.log});
let uncertain=false;
const device={folder,session:()=>app.session,context:()=>app.webview,uncertain:()=>uncertain,timeout:()=>{uncertain=true;},
  tools:opts=>deviceTools({...opts,isolatedRoot:app.root})};
const lease=exclusiveDevice();
const render=imageFilter({tools,work:folder});
const nav=planningDevice({device,lease,enabled:()=>true,context:()=>({}),render});
const planner=suiteAgent({config,scheduler:aiScheduler(),suite:{id:'visual',title:'视觉导航验证'}});
let verified=false;const scrolls=[];
try{
  const targets=[randomInt(3),randomInt(3)];
  await app.js(`const [id,targets]=arguments;const root=document.getElementById(id);
    root.style.cssText='position:fixed;inset:0;z-index:2147483647;background:white;padding:10vh 5vw;text-align:center;color:#182644';
    root.dataset.visits='';function show(depth){root.dataset.depth=depth;root.replaceChildren();
      const h=document.createElement('h1');h.textContent=['视觉导航首页','第二层页面','已到达终点'][depth];h.style.fontSize='32px';root.append(h);
      if(depth>0){const back=document.createElement('button');back.textContent='返回';back.type='button';back.style.cssText='font-size:24px;padding:16px';back.onclick=()=>show(depth-1);root.append(back);}
      if(depth<2){const grid=document.createElement('div');grid.style.cssText='display:flex;justify-content:space-around;margin-top:19vh';root.append(grid);
        for(let i=0;i<3;i++){const b=document.createElement('button');b.type='button';b.setAttribute('role','link');b.setAttribute('aria-label','图形入口');
          b.style.cssText='width:21vw;height:21vw;border-radius:50%;border:0;background:'+(i===targets[depth]?'#fa8211':'#3252cc');
          b.onclick=()=>{root.dataset.visits+=i;if(i===targets[depth])show(depth+1);};grid.append(b);}}
    }show(0);`,targets);
  const state=()=>app.js('const root=document.getElementById(arguments[0]);return [root.dataset.depth,root.dataset.visits];');
  await app.js(`const root=document.getElementById(arguments[0]);const box=document.createElement('div');
    box.id='scroll-lab';box.style.cssText='position:absolute;inset:15%;overflow:auto;background:white;z-index:2';
    const paper=document.createElement('div');paper.textContent='区域滚动验证';paper.style.cssText='width:240vw;height:240vh;font-size:30px';box.append(paper);root.append(box);`);
  for(const direction of ['down','up','right','left']){
    const frame=await nav.inspect();assert.ok(frame?.image);
    const position=()=>app.js(`const box=document.getElementById('scroll-lab');return [box.scrollLeft,box.scrollTop,window.scrollY]`);
    const before=await position();
    console.log('滚动区域',direction,before,await app.js(`const b=document.getElementById('scroll-lab');return [b.clientWidth,b.scrollWidth,b.clientHeight,b.scrollHeight,b.contains(document.elementFromPoint(innerWidth/2,innerHeight*.45))]`));
    assert.ok(await nav.operate(`swipe:${direction}:250:250:500:400`,frame.signature));
    const after=await position();const axis=['down','up'].includes(direction)?1:0;
    assert.equal(before[2],after[2]);assert.equal(before[1-axis],after[1-axis]);
    assert.ok((after[axis]-before[axis])*(direction==='down'||direction==='right'?1:-1)>0);
    scrolls.push({direction,before,after});
  }
  await app.js(`document.getElementById('scroll-lab').remove()`);
  const first=await nav.inspect();assert.ok(first?.image,'真实画面不可用');
  const crop=await nav.inspect([50,150,900,600]);assert.ok(crop?.image);assert.notDeepEqual(first.image,crop.image);
  await writeFile(join(folder,'screen.png'),first.image,{mode:0o600});await writeFile(join(folder,'crop.png'),crop.image,{mode:0o600});
  const title='每层只根据画面用 point:x:y 点击橙色圆形，进入第二层再进入终点。到终点后用 back 逐级返回两次，回到首页后再执行 script:check-route，不能提前执行。';
  await planner.begin({id:'visual-journey',title},{startup:true});
  await planner.before({action:'check-route',expect:'returned-home'},nav);
  assert.deepEqual(await state(),['0',targets.join('')]);verified=true;
}finally{
  const events=planner.take();
  try {await writeFile(join(folder,'result.json'),JSON.stringify({verified,scrolls,events},null,2));}
  finally{try{await planner.close();}finally{await app.close();}}
}
console.log('通过：两级视觉导航及返回');
