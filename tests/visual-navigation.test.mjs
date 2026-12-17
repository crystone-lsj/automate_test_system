import test from 'node:test';
import assert from 'node:assert/strict';
import {exclusiveDevice} from '../agent/device.mjs';
import {composeFrame,applyVisual,withFrame} from '../agent/visual-frame.mjs';
import {acceptsAction,visualCommand,swipePath} from '../agent/visual-actions.mjs';
import {planningDevice} from '../agent/planning-device.mjs';
import {suiteAgent} from '../agent/suite-agent.mjs';
import {aiScheduler} from '../agent/ai-scheduler.mjs';
const node=(type,label,x,y,w,h)=>`<XCUIElementType${type} visible="true" x="${x}" y="${y}" width="${w}" height="${h}" label="${label}"/>`;
const app=node('Application','学什么',0,0,500,1000),box=node('WebView','',0,100,500,800);
const back=node('Button','返回',10,34,60,40),tree=app+back+box+box;
const link={label:'图形入口',role:'link',clickable:true,x:100,y:200,width:100,height:100};
const web={width:500,height:800,page:'/lab',key:'proof',rows:[link]};
const context=()=>({phase:'business'});
function fixture(){
  const f={tree,web,current:'NATIVE_APP',calls:[],frames:[]};
  f.api={async visual(op,...args){
    f.calls.push([op,...args]);if(op==='tree')return f.tree;if(op==='read')return f.web;
    if(op==='image')return Buffer.from('sensitive');return true;
  },async invoke(name,args){
    if(name==='switch_context')f.current=args.id;
    if(name==='get_webviews')return {webviews:[{id:'WEBVIEW_1'}]};
  }};
  f.nav=planningDevice({device:{context:()=>f.current,session:()=>1,uncertain:()=>false,tools:()=>f.api},context,enabled:()=>true,log:()=>{},lease:exclusiveDevice(),render:async(raw,options)=>{
    f.frames.push(options);if(f.fail)throw Error();return {image:Buffer.from('masked')};
  }});return f;
}
test('5.2 combined native and H5 coordinates, nested duplicate boxes, context restoration',async()=>{
  const f=fixture(),frame=await f.nav.inspect();assert.equal(frame.summary.surface,'mixed');
  assert.deepEqual(frame.summary.controls[1].rect,[200,300,200,100]);assert.ok(frame.actions.includes('back'));
  assert.equal(f.current,'NATIVE_APP');assert.ok(await f.nav.operate('point:300:350',frame.signature));
  assert.deepEqual(f.calls.at(-1),['click','proof',0,[150,250]]);assert.equal(f.current,'NATIVE_APP');
  assert.equal(await f.nav.operate('point:300:350',frame.signature),false);
  assert.equal(composeFrame(app+box+node('WebView','',0,300,450,500),web,'w'),undefined);
  assert.equal(composeFrame(app+back).surface,'native');
});
test('5.2 no action for stale, ambiguous, blocked or privileged targets',async()=>{
  const f=fixture(),frame=await f.nav.inspect();f.web={...web,key:'changed',rows:[{...link,label:'立即支付'}]};
  assert.equal(await f.nav.operate('point:300:350',frame.signature),false);
  assert.equal(f.calls.filter(c=>c[0]==='click').length,0);
  for(const label of ['支付密码','确认支付','立即付款','保存地址','提交作业','删除订单','注销']){
    const current=composeFrame(tree,{...web,rows:[{...link,label}]},'w');
    if(current)assert.equal(await applyVisual(f.api,current,'point:300:350'),false);
  }
  const duplicate=composeFrame(tree,{...web,rows:[link,link]},'w');
  assert.equal(await applyVisual(f.api,duplicate,'point:300:350'),false);
  f.tree+=node('Alert','提示',0,0,500,1000);assert.equal(await f.nav.inspect(),undefined);
});
test('5.2 channel grants require exact semantic match, independent of checkout action',()=>{
  const channel={...link,role:'button',channel:'微信支付',label:'微信支付推荐',context:'微信支付 推荐'};
  const choices=['微信支付'];
  const effect=(row,grants)=>composeFrame(tree,{...web,rows:[row]},'w',grants).rows.at(-1).effect;
  assert.equal(effect(channel),undefined);assert.equal(effect(channel,choices),'select');
  assert.equal(effect({...channel,context:'确认支付'},choices),undefined);
  assert.equal(effect({...channel,dialog:true},choices),undefined);
});
test('5.2 malformed coordinates are refused, swipe directions map to in-region gestures',()=>{
  for(const s of ['point:1000:1','point:-1:5','point:1.2:9','crop:1:1:999:1000','swipe:unknown:0:0:50:50','swipe:up:0:0:30:40'])assert.equal(visualCommand(s),undefined);
  for(const d of ['up','down','left','right']){
    const [a,b]=swipePath(visualCommand(`swipe:${d}:100:100:500:400`));
    const axis=['left','right'].includes(d)?0:1;assert.equal(a[1-axis],b[1-axis]);
    assert.ok((b[axis]-a[axis])*(d==='down'||d==='right'?-1:1)>0);
  }
  assert.equal(acceptsAction({phase:'plan',actions:[]},'point:100:120'),false);
});
test('5.2 crop uses only sanitized images and failed redaction drops image and coordinate permission',async()=>{
  const f=fixture();let counter=0;
  const planner=suiteAgent({suite:{id:'test'},scheduler:aiScheduler(),log:()=>{},connect:async()=>({close(){},async decide({image,summary}){
    if(summary.phase==='start')return {action:'prepare-session'};
    assert.equal(image.toString(),'masked');assert.doesNotMatch(JSON.stringify(summary),/sensitive/);
    return {action:counter++?'script:check':'crop:150:100:500:500'};
  }})});
  await planner.begin({id:'image'},{startup:true});assert.equal(await planner.before({action:'check'},f.nav),'check');
  assert.deepEqual(f.frames.map(f=>f.crop),[null,[150,100,500,500]]);await planner.close();
  f.fail=true;const fallback=await f.nav.inspect();assert.equal(fallback.image,undefined);
  assert.equal(await f.nav.operate('point:300:350',fallback.signature),false);
});
test('5.2 native back and regional drag are scoped and an ambiguous WebView restores state',async()=>{
  const f=fixture();const native=composeFrame(app+back+node('ScrollView','',0,50,500,900));
  assert.ok(await applyVisual(f.api,native,'tap:0'));assert.equal(f.calls.at(-1)[0],'nativeTap');
  assert.ok(await applyVisual(f.api,native,'swipe:left:200:150:500:500'));assert.equal(f.calls.at(-1)[0],'drag');
  const original=f.api.invoke;f.api.invoke=(name,args)=>name==='get_webviews'?{webviews:[{id:'A'},{id:'B'}]}:original(name,args);
  assert.equal(await withFrame(f.api,'NATIVE_APP',[],assert.fail),undefined);assert.equal(f.current,'NATIVE_APP');
});
test('5.2 visual fault recovery accepts only a fresh host predicate result',async()=>{
  const f=fixture();
  const planner=suiteAgent({suite:{id:'test'},scheduler:aiScheduler(),log:()=>{},connect:async()=>({close(){},async decide({image,summary}){
    if(summary.phase==='start')return {action:'prepare-session'};
    assert.equal(image.toString(),'masked');return {action:'point:300:350'};
  }})});
  await planner.begin({id:'fault'},{startup:true});
  const result=await planner.recover({...f.nav,check:async()=>({ok:f.calls.some(([operation])=>operation==='click'),value:'fresh-id'})});
  assert.deepEqual(result,{ok:true,value:'fresh-id'});await planner.close();
});

test('settling skips transient frames and loading skeletons before requiring two stable observations',async()=>{
  const {waitForStableFrame}=await import('../agent/planning-device.mjs');
  const frame=(state,loading=false,back=false)=>({summary:{state,loading},actions:back?['back']:[]});
  const original=frame('origin'), destination=frame('course-list',false,true);
  const frames=[original,undefined,frame('course-list',true,true),frame('course-list'),destination,destination];
  let elapsed=0;
  const result=await waitForStableFrame(async(_,settings)=>{
    assert.equal(settings.structureOnly,true);
    return frames.shift();
  },{previous:original,requireBack:true,clock:()=>elapsed,sleep:async ms=>{elapsed+=ms;}});
  assert.equal(result,destination);
  assert.equal(elapsed,2500);
  assert.equal(frames.length,0);
  assert.equal(await waitForStableFrame(async()=>frame('course-list',true,true),{
    previous:original,timeout:1500,clock:()=>elapsed,sleep:async ms=>{elapsed+=ms;},
  }),undefined);
});

test('assertion evidence is observable without creating navigation capabilities',async()=>{
  const f=fixture();
  const nav=planningDevice({device:{context:()=>f.current,session:()=>1,uncertain:()=>false,tools:()=>f.api},context:()=>({phase:'assertion'}),enabled:()=>true,log:()=>{},lease:exclusiveDevice(),render:async()=>({image:Buffer.from('masked'),lines:[{}]})});
  assert.equal(await nav.inspect(),undefined);
  const frame=await nav.inspect(null,{assertion:true});assert.equal(frame.image.toString(),'masked');assert.equal(frame.summary.ocrLines,1);
  assert.equal(frame.actions,undefined);assert.equal(await nav.operate('tap:0',frame.signature),false);
  assert.ok(!f.calls.some(([name])=>['nativeTap','click','drag'].includes(name)));
});
