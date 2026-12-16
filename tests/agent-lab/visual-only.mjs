// No control names, positions, DOM or OCR are supplied to the model. The host
// only permits click() inside a freshly checked, isolated test region.
import {prepare} from '../sdk-lab/ipad.mjs';
import {session} from './session.mjs';
import {wdaPort,bundleId} from '../../ios-device-session.mjs';
import {randomInt} from 'node:crypto';
import {mkdtemp,writeFile} from 'node:fs/promises';
import {resolve,join} from 'node:path';
import {setTimeout as delay} from 'node:timers/promises';
import {promisify} from 'node:util';
import {execFile} from 'node:child_process';
const dir=await mkdtemp(resolve('reports/visual-only-'));
console.log('纯视觉实验',dir);
let app,agent;
const results=[];
const wda=async path=>{const r=await fetch(`http://127.0.0.1:${wdaPort}${path}`,{signal:AbortSignal.timeout(12000)});if(!r.ok)throw Error('WDA');return (await r.json()).value;};
async function foreground(){if((await wda('/wda/activeAppInfo')).bundleId!==bundleId)throw Error('App 未处于前台');}
try{
  app=await prepare({folder:dir,heading:'视觉验证',labels:[],target:'',complete:'',navigationLab:true,onStage:console.log});
  agent=await session('仅凭这张截图找到橙色圆形的中心。每轮随机位置不同。不要猜控件编号。用 point:x:y 操作当前图像，坐标是相对于整张截图的千分比。');
  const positions=[];
  for(let round=0;round<3;round++){
    const choices=Array.from({length:9},(_,i)=>i).filter(i=>!positions.includes(i));
    const target=choices[randomInt(choices.length)];positions.push(target);
    await app.js(`const [id,round,answer]=arguments;const root=document.getElementById(id);root.replaceChildren();root.style.cssText='position:fixed;inset:0;z-index:2147483647;background:white;display:grid;grid-template-columns:repeat(3,1fr);grid-template-rows:repeat(3,1fr);padding:8vh 5vw;place-items:center;';root.dataset.round=round;root.dataset.picked='';
      for(let i=0;i<9;i++){const b=document.createElement('button');b.type='button';b.style.cssText='border:0;border-radius:50%;width:19vmin;height:19vmin;background:'+(i===answer?'#f58016':'#3467c9');b.onclick=e=>{e.stopPropagation();root.dataset.picked=i;};root.append(b);}`,round,target);
    await delay(500);await foreground();
    const file=join(dir,`${round}.png`);
    await writeFile(file,Buffer.from(await wda('/screenshot'),'base64'),{mode:0o600});await foreground();
    await promisify(execFile)('/usr/bin/sips',['-Z','960',file]);
    const {result,usage}=await agent.turn(file,{surface:'isolated',actions:['point:x:y']},async action=>{
      const match=/^point:(\d{1,3}):(\d{1,3})$/.exec(action);if(!match)return {action:'rejected'};
      await foreground();
      const chosen=await app.js(`const [id,round,x,y]=arguments;const root=document.getElementById(id);if(root?.dataset.round!==String(round))return -1;
        const b=document.elementFromPoint(x*innerWidth/1000,y*innerHeight/1000);
        if(!b || b.parentElement!==root || b.tagName!=='BUTTON')return -1;
        b.click();return Number(root.dataset.picked);`,round,+match[1],+match[2]);
      return {action,chosen};
    });
    results.push({round,target,...result,verified:result.chosen===target,usage});console.log(round,result,results.at(-1).verified);
    await writeFile(join(dir,'result.json'),JSON.stringify(results,null,2));
  }
  if(results.some(r=>!r.verified))process.exitCode=1;
}finally{try{await agent?.close();}finally{await app?.close();}}
