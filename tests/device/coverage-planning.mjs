// The fixture owns labels and the independent oracle. The production planner
// receives only the goal and live frames, with no legacy discovery or replay.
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
const folder=await mkdtemp(resolve('reports/coverage-')),tools=resolve('.ios-smoke-tools');
console.log('5.5 真机隔离验收',folder);
const config=await readRecoveryConfig(tools);
assert.ok(config.key,'未配置网关');
const title='自主寻找能查看天文观测实践课内容的路径。只有看到具体实验内容时才提出候选场景，完成后恢复初始页。';
const planner=suiteAgent({config,scheduler:aiScheduler(),suite:{id:'coverage-lab',title},exploration:true});
const app=await prepare({folder,heading:'探索',labels:[],target:'',complete:'',navigationLab:true,onStage:console.log});
let uncertain=false,verified=false;
try{
  const device={folder,session:()=>app.session,context:()=>app.webview,uncertain:()=>uncertain,timeout:()=>{uncertain=true;},
    tools:opts=>deviceTools({...opts,isolatedRoot:app.root})};
  const nav=planningDevice({device,lease:exclusiveDevice(),enabled:()=>true,context:()=>({}),render:imageFilter({tools,work:folder})});
  const labels=[['戏剧排练厅','星空研习社'],['月相记录实验','植物图鉴']].map(pair=>randomInt(2)?pair:pair.reverse());
  await app.js(`const [id,pairs]=arguments,root=document.getElementById(id);
    root.style.cssText='position:fixed;inset:0;z-index:2147483647;background:white;padding:10vh;color:#182644;text-align:center';
    function show(depth){root.replaceChildren();root.dataset.depth=depth;
      if(depth===2)root.dataset.found='yes';
      const h=document.createElement('h1');h.textContent=depth<0?'暂无活动':['社团活动','本期课题','实验内容：连续记录月亮形状并绘制变化曲线'][depth];root.append(h);
      const add=(text,next,link)=>{const b=document.createElement('button');b.type='button';b.textContent=text;
        if(link)b.setAttribute('role','link');b.style.cssText='margin:20px;padding:20px;font-size:26px;background:#eee';
        b.onclick=e=>{e.stopPropagation();show(next);};root.append(b);};
      if(depth!==0)add('返回',depth<0?-depth-1:depth-1,false);
      for(const label of pairs[depth]??[])add(label,['星空研习社','月相记录实验'].includes(label)?depth+1:-depth-1,true);
    }show(0);`,labels);
  await planner.begin({id:'fresh',title},{startup:true});
  await planner.explore({...nav,step:'discovery'});
  assert.deepEqual(await app.js('const el=document.getElementById(arguments[0]);return [el.dataset.depth,el.dataset.found]'),['0','yes']);
  assert.ok(planner.coverage().scenarios.some(s=>s.path.join('/')==='星空研习社/月相记录实验'));
  verified=true;
}finally{
  try{await writeFile(join(folder,'result.json'),JSON.stringify({device:'iPad',model:'gateway',fixture:'isolated',verified,coverage:planner.coverage(),events:planner.take()},null,2));}
  finally{try{await planner.close();}finally{await app.close();}}
}
console.log('通过：无入口匹配规则，发现目标场景并恢复原页面');
