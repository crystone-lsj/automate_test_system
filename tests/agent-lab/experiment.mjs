import {mkdir,mkdtemp,writeFile,readFile,rmdir,chmod} from 'node:fs/promises';
import {join,resolve} from 'node:path';
import {spawn} from 'node:child_process';
import {once} from 'node:events';
import {setTimeout as delay} from 'node:timers/promises';
import {bundleId,createDriver,wiredDevices,request,wdaPort} from '../../ios-device-session.mjs';
import {nativeElements} from '../../ios-mcp-device.mjs';
import {digest} from '../../agent/device.mjs';
import {localVision} from '../../locator/vision.mjs';
import {session} from './session.mjs';
import {dom,permission,signature,targetFor,clean,hintFor} from './controls.mjs';
const tools=resolve('.ios-smoke-tools'),lock=join(tools,'one-click.lock');
const folder=await mkdtemp(resolve('reports/agent-visual-'));
const goal='在学什么从选课首页购物车验证选课及结算。若空则选一门正价可添加课程，允许加购一门；已有课程则选择一个正价课段。确认订单时检查地址、优惠方案、优惠券及实际展示的支付方式，保留或选择一个可用渠道。允许勾选本单服务协议用于检查按钮状态。必须在截图中看到选中渠道本身（必要时滚动），再到正金额立即支付按钮可用时 done。若历史建议与界面匹配可用 reuse 代替 tap，不匹配时自己选择。严格禁止点最终支付或报名。';
const driver=createDriver(tools),events=[],seen=new Map();
const report={goal,device:'iPad',model:'gateway',events,verified:false};
console.log('隔离实验目录',folder);
const priorId=process.argv[2];
let prior=[];
if(priorId){
  if(!/^agent-visual-[a-zA-Z0-9]{6}$/.test(priorId))throw Error('实验目录编号无效');
  const previous=JSON.parse(await readFile(resolve('reports',priorId,'result.json'),'utf8'));
  if(!previous.verified)throw Error('未通过的路径不可复用');
  prior=previous.events;report.reference=priorId;
}
let sawChannel=false;
let id,agent,context='NATIVE_APP',added=false,cart=false,image;
const call=(method,path,body)=>request(method,`/session/${id}${path}`,body,15000);
const execute=(script,...args)=>call('POST','/execute/sync',{script,args});
const select=async name=>{if(context!==name){await call('POST','/context',{name});context=name;}};
async function wda(path,body){
  const res=await fetch(`http://127.0.0.1:${wdaPort}${path}`,{method:body?'POST':'GET',headers:{'content-type':'application/json'},body:body?JSON.stringify(body):undefined,signal:AbortSignal.timeout(14000)});
  const response=await res.json();if(!res.ok||response.value?.error)throw Error('WDA observation failed');return response;
}
async function foreground(){if((await wda('/wda/activeAppInfo')).value.bundleId!==bundleId)throw Error('已离开测试应用，停止实验');}
const js=(...args)=>execute(`return (${dom.toString()})(...arguments)`,...args);
const recognize=localVision({tools,work:folder,screenshot:async()=>image});
async function capture(file){
  await foreground();image=(await wda('/screenshot')).value;await foreground();
  const lines=await recognize();if(!lines.length)throw Error('未完成本地截图脱敏');
  if(lines.some(e=>/验证码登录|支付密码|输入密码|确认付款/.test(e.label)))throw Error('受保护页面，停止实验');
  const proc=spawn(join(tools,'vision/bin/python'),['tests/agent-lab/mask.py',JSON.stringify(lines),file],{stdio:['pipe','ignore','inherit']});
  const closed=once(proc,'close');proc.stdin.end(Buffer.from(image,'base64'));if((await closed)[0])throw Error('截图脱敏失败');image=undefined;
}
async function observe(){
  await foreground();
  const sid=(await wda('/status')).sessionId;
  const tree=(await wda(`/session/${sid}/source`)).value;
  if(/<XCUIElementType(?:Alert|Sheet|SecureTextField|Keyboard)\b[^>]*visible="true"/.test(tree))throw Error('受保护原生界面');
  const root=tree.match(/<XCUIElementTypeApplication\b[^>]+>/)?.[0];
  const size=(tag,name)=>Number(tag?.match(new RegExp(`\\b${name}="(\\d+(?:\\.\\d+)?)"`))?.[1]);
  const width=size(root,'width'),height=size(root,'height');if(!width||!height)throw Error('无法获取界面尺寸');
  const views=[...tree.matchAll(/<XCUIElementTypeWebView\b[^>]*visible="true"[^>]*>/g)].map(m=>m[0]);
  const box=views.sort((a,b)=>size(b,'height')-size(a,'height'))[0];
  const native=nativeElements(tree);let surface='native',page='native',rows=[],flags={},features,channelVisible=false;
  if(box){
    const list=await execute('mobile: getContexts',{waitForWebviewMs:0});
    const eligible=list.filter(v=>v.id?.startsWith('WEBVIEW') && (!v.bundleId||v.bundleId===bundleId));
    for(const view of eligible.reverse()){
      try{await select(view.id);const state=await js('read');if(!state)continue;
        surface='web';page=state.page;flags=state.flags;features=state.features;channelVisible=state.channelVisible;
        const sx=size(box,'width')/width,sy=size(box,'height')/height;
        rows=state.rows.filter(r=>r.onScreen).map(r=>({...r,raw:JSON.stringify(r),x:Math.round(size(box,'x')*1000/width+r.x*sx),y:Math.round(size(box,'y')*1000/height+r.y*sy),w:Math.round(r.w*sx),h:Math.round(r.h*sy)}));break;
      }catch(e){if(!['no such window','no such frame'].includes(e.webdriverError))throw e;}
    }
  }
  if(surface==='native')await select('NATIVE_APP');
  const nr=native.filter(e=>e.clickable && ['Button','Link','Image','StaticText'].includes(e.role)).map(e=>({label:e.label,role:e.role,native:true,x:Math.round(e.x*1000/width),y:Math.round(e.y*1000/height),w:Math.round(e.width*1000/width),h:Math.round(e.height*1000/height)}));
  rows.push(...nr.filter(e=>surface==='native'||(e.y+e.h/2)*height/1000<size(box,'y')||(e.y+e.h/2)*height/1000>size(box,'y')+size(box,'height')));
  for(const row of rows)row.effect=permission(row,row.native?'native':'web');
  const controls=rows.map((r,i)=>({id:i,label:clean(r.label),role:r.role,selected:r.selected,rect:[r.x,r.y,r.w,r.h],allowed:r.effect??false}));
  return {surface,page,rows,controls,flags,features,channelVisible,sid,width,height,key:digest([context,page,rows.map(signature)])};
}
async function perform(frame,action){
  if(['done','blocked','wait'].includes(action))return {action};
  const fresh=await observe();if(frame.key!==fresh.key)return {action:'stale'};
  await foreground();
  if(['down','up','left','right'].includes(action)){
    if(fresh.surface==='web')return {action,moved:await js(action)};
    await wda(`/session/${fresh.sid}/wda/swipe`,{direction:({down:'up',up:'down',left:'right',right:'left'})[action]});return {action};
  }
  const hint=hintFor(fresh,prior);
  const row=action==='reuse'&&hint?fresh.rows[hint.id]:targetFor(action,fresh.rows);
  if(!row?.effect || row.effect==='add'&&added)return {action:'denied'};
  if(row.effect==='add')added=true;
  if(row.native)await wda(`/session/${fresh.sid}/wda/tap`,{x:Math.round((row.x+row.w/2)*fresh.width/1000),y:Math.round((row.y+row.h/2)*fresh.height/1000)});
  else if(!await js('tap',row.i,row.raw))return {action:'stale'};
  if(/购物车|选课单|home[_ ]shop/i.test(row.label))cart=true;
  return {action:action.startsWith('point:')?'point':'tap',reused:action==='reuse',effect:row.effect,target:signature(row)};
}
const save=()=>writeFile(join(folder,'result.json'),JSON.stringify(report,null,2),{mode:0o600});
await mkdir(lock);
try{
  const devices=await wiredDevices();if(devices.length!==1||devices[0].hardwareProperties.deviceType!=='iPad')throw Error('需要唯一 USB iPad');
  id=await driver.start({deviceId:devices[0].hardwareProperties.udid,hybrid:true,onStage:console.log});
  await execute('mobile: terminateApp',{bundleId});await execute('mobile: launchApp',{bundleId});await delay(3500);
  agent=await session(goal);report.model=agent.model;
  while(true){
    const frame=await observe();const n=events.length+1,file=join(folder,`${n}.jpg`);
    console.log('观察',n,frame.surface,frame.controls.filter(c=>c.allowed||c.role==='Button').map(c=>`${c.id} ${c.label.slice(0,16)}`).join(' | '),frame.flags);
    await capture(file);await chmod(file,0o600);
    if(frame.flags.order){report.features=frame.features;sawChannel ||= frame.channelVisible;}
    const hint=hintFor(frame,prior);
    const observation={hint,channelSeen:sawChannel,surface:frame.surface,controls:frame.controls.slice(0,80),previous:events.at(-1)?.action,history:events.slice(-5).map(e=>e.effect??e.action)};
    const {result,usage}=await agent.turn(file,observation,action=>perform(frame,action));
    report.lastUsage=usage; // Thread usage snapshots, not a billing total.
    events.push({n,surface:frame.surface,before:frame.key,...result,usage});await save();console.log('Agent',n,result);
    if(result.action==='done'){
      const final=await observe();report.checks={cart,sawChannel,checkout:events.some(e=>e.effect==='checkout'),...final.flags};
      report.verified=['cart','checkout','order','positive','enabled','channel','agreed','sawChannel'].every(k=>report.checks[k]===true);break;
    }
    if(result.action==='blocked')break;
    const edge=digest([frame.key,result]);seen.set(edge,(seen.get(edge)??0)+1);
    if(seen.get(edge)>=3)throw Error('相同页面连续无进展，暂停实验');
    await delay(900);
  }
  console.log('独立检查',report.checks);if(!report.verified)process.exitCode=1;
}finally{
  try{await save();}finally{try{await agent?.close();}finally{try{await driver.stop();}finally{await rmdir(lock);}}}
}
