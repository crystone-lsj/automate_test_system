import assert from 'node:assert/strict';
import {mkdir,mkdtemp,writeFile} from 'node:fs/promises';
import {resolve,join} from 'node:path';
import {prepare} from '../sdk-lab/ipad.mjs';
import {deviceTools} from '../../ios-mcp-device.mjs';
import {exclusiveDevice} from '../../agent/device.mjs';
import {assertionDevice} from '../../agent/assertion-review.mjs';
await mkdir('reports',{recursive:true});
const folder=await mkdtemp(resolve('reports/assertion-scroll-'));
console.log(folder);
const app=await prepare({folder,heading:'滚动测试',labels:[],target:'',complete:'',navigationLab:true,onStage:console.log});
const report={device:'iPad',fixture:'isolated',model:'none',verified:false,moves:[]};
try{
  await app.js(`const root=document.getElementById(arguments[0]);
    root.style.cssText='position:fixed;inset:0;z-index:2147483647;background:white;overflow:auto';
    const paper=document.createElement('div');paper.style.cssText='width:250vw;height:250vh;background:linear-gradient(45deg,#fff,#cff)';
    paper.textContent='滚动测试';root.replaceChildren(paper);`);
  const position=()=>app.js('const el=document.getElementById(arguments[0]);return [el.scrollLeft,el.scrollTop,window.scrollY]');
  let uncertain=false;
  const device={session:()=>app.session,folder,context:()=>app.webview,uncertain:()=>uncertain,timeout:()=>{uncertain=true;},
    tools:opt=>deviceTools({...opt,isolatedRoot:app.root})};
  const review=assertionDevice({device,lease:exclusiveDevice(),enabled:()=>true,context:()=>({phase:'assertion',stepId:'scroll-test'})});
  console.log('测试区尺寸',await app.js('const el=document.getElementById(arguments[0]);return [el.clientHeight,el.scrollHeight,el.clientWidth,el.scrollWidth,el.contains(document.elementFromPoint(innerWidth/2,innerHeight/2))]'));
  for(const direction of ['down','up','right','left']){
    const before=await position(),frame=await review.capture();assert.ok(frame?.scrollable);
    assert.ok(await review.scroll(frame.state,direction));
    const after=await position(),axis=['down','up'].includes(direction)?1:0;
    report.moves.push({direction,before,after});console.log(direction,before,after);
    assert.ok((after[axis]-before[axis])*(['right','down'].includes(direction)?1:-1)>0);
    assert.equal(before[1-axis],after[1-axis]);assert.equal(before[2],after[2]);
  }
  report.verified=true;
}finally{
  try{await writeFile(join(folder,'result.json'),JSON.stringify(report,null,2));}finally{await app.close();}
}
