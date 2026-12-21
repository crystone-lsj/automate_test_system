import {deviceTools, nativeElements} from '../ios-mcp-device.mjs';
import {deviceChannel} from './sdk-device.mjs';
import {digest} from './device.mjs';
import {imageFilter,privateLine,protectedText} from './visual-image.mjs';
import {withFrame} from './visual-frame.mjs';
import {setTimeout as delay} from 'node:timers/promises';

const native='NATIVE_APP';
const mutations=new Set(['click_element','go_back','input_text','scroll_page','get_playback_progress','switch_context']);
const normalize=s=>String(s??'').replace(/\d+分\d+秒|\d+:\d+|\d+秒后/g,'#');
const controlKey=e=>[e.role,normalize(e.label),!!e.clickable,e.x,e.y];
export const pageKey=data=>digest([data.surface,data.page,data.elements.map(controlKey)]);

// This object lives in the MCP device worker. Commands go straight to WDA or
// Appium. The runner never constructs a per-screen list of action proposals.
export function directDevice({session,initialContext=native,folder,tools,work,vision,info,deadline,probe,navigation,maxMoves=48,allowBusinessWrites=false},factory=deviceTools){
  let context=initialContext,uncertain=false,stopped=false,moves=0,stalled=0,root,last,returned=false,leftOrigin=false;
  const seen=new Set(),frames=[],actions=[];
  let calls=0,reached=false;
  let observedTarget=false,clickedTarget=false;
  const remaining=()=>deadline-Date.now();
  const api=factory({session,initialContext,folder,agentOnly:true,allowBusinessWrites,allowPaymentEntry:allowBusinessWrites,remaining,onTimeout:()=>{uncertain=true;}});
  const render=vision && imageFilter({tools,work});
  const read=()=>api.invoke(context===native?'get_native_elements':'get_web_elements',{});
  const valid=data=>!data.blocked && !data.loading && !data.elements.some(e=>
    protectedText(e.label) && !/^(拍照上传|未能识别到题目)$/.test(e.label));
  function remember(data){
    if(!valid(data))throw Error('受保护或尚未加载');
    const key=pageKey(data);
    root??=key;last=key;returned=root===key;
    if(!returned)leftOrigin=true;
    const fresh=!seen.has(key);seen.add(key);
    const counts={};
    for(const e of data.elements)if(e.label&&!privateLine(e.label)){
      const tag=digest(normalize(e.label));counts[tag]=(counts[tag]??0)+1;
    }
    frames.push({key,counts});if(frames.length>64)frames.shift();
    return fresh;
  }
  function sanitize(view){
    const elements=view.elements.map(e=>privateLine(e.label)||privateLine(e.context)?
      {...e,label:'[已隐藏]',context:'',clickable:false,search:false}:e);
    if(navigation && view.surface===native){
      // Keep duplicate labels distinguishable without exposing coordinates.
      const peers=elements.filter(e=>e.label===navigation.text && e.clickable && Number.isFinite(e.y));
      const levels=[...new Set(peers.map(e=>e.y))].sort((a,b)=>a-b);
      if(levels.length>1)for(const e of peers){
        const hint='同名控件自上而下第'+(levels.indexOf(e.y)+1)+'行，共'+levels.length+'行';
        elements[elements.indexOf(e)]={...e,context:[e.context,hint].filter(Boolean).join(' ')};
      }
    }
    return {...view,elements};
  }
  const invoke=async(name,args)=>{
    const mutation=mutations.has(name);
    if(mutation && !['click_element','input_text'].includes(name)){
      // Element writes already validate their cached token against a fresh
      // view inside deviceTools. Another observation would invalidate it.
      if(uncertain || remaining()<=0)throw Error('设备状态不确定');
      const data=await read();
      if(!valid(data))throw Error('设备状态变化');
      if(!root)remember(data);
    }
    const before=last,source=context===native?'native':'web';
    let result;
    try{result=await api.invoke(name,args);}catch(error){if(mutation && error.code!=='DEVICE_PRECHECK')uncertain=true;throw error;}
    if(name==='switch_context')context=result.context;
    if(!mutation){
      if(result.elements && ['get_native_elements','get_web_elements'].includes(name)){
        if(!valid(result))return {...result,blocked:true};
        if(result.surface===context && !args.filter)remember(result);
        return sanitize(result);
      }
      return result;
    }
    moves++;returned=false;
    const event={action:name,source:'sdk',surface:source,before,changed:false};
    if(name==='scroll_page')event.direction=args.direction;
    actions.push(event);
    await delay(240);
    if(probe && !uncertain && context===initialContext){
      clickedTarget=!!navigation && name==='click_element' && result.label===navigation.text;
      reached=await probe(clickedTarget);
      if(reached)return {...result,goalReached:true};
    }
    try{
      const view=await read();
      if(valid(view)){
        const fresh=remember(view);
        // Reuse this read as the next MCP observation. The channel applies
        // the same masking, action policy and fresh-ID checks as a manual read.
        result={...result,nextView:sanitize(view)};
        event.after=last;event.changed=before!==last;
        if(event.changed)clickedTarget=false;
        stalled=fresh?0:stalled+1;
      }else stalled++;
    }catch{stalled++;}
    return result;
  };
  const channel=deviceChannel({invoke,initialContext,info,grants:allowBusinessWrites?['business-write','payment-entry']:[],maxActions:maxMoves,maxCalls:maxMoves*5,
    authorize:name=>!uncertain && !stopped && remaining()>100 && (!mutations.has(name)||moves<maxMoves && (stalled<5 || name==='go_back'))});
  async function call(name,args={}){
    if(reached)return {goalReached:true,done:true};
    if(clickedTarget)return {done:true,goalReached:false,error:'目标已点击，仅由原脚本复核落地页，禁止补点'};
    if(++calls>maxMoves*5)return {error:'已达到本次工具调用上限'};
    if(stopped || uncertain || remaining()<100)return {error:'设备已归还或现场不确定'};
    if(name==='compare_evidence'){
      // Compare immutable observations in the worker. Never evaluate model code.
      const label=args.text;
      if(typeof label!=='string'||!label.trim()||label.length>100||privateLine(label))return {error:'请使用非敏感页面文案'};
      const key=digest(normalize(label));
      channel.events.push({tool:name,ok:true});
      return {counts:frames.map(f=>f.counts[key]??0),observations:frames.length,scope:'visible-only'};
    }
    if(name==='get_screenshot' && render){
      const image=await withFrame(api,context,[],async frame=>{
        if(frame.loading || nativeElements(frame.tree).some(e=>protectedText(e.label)))return;
        return render(await api.visual('image'),{aspect:frame.width/frame.height,mask:frame.mask,assertion:true});
      }).catch(error=>{if(error.code==='RESTORE_FAILED')uncertain=true;});
      if(uncertain)return {error:'上下文未恢复'};
      if(image?.image)channel.events.push({tool:name,ok:true});
      if(image?.image)return {content:[{type:'image',mimeType:'image/png',data:image.image.toString('base64')}]};
    }
    const result=await channel.call(name,args);
    if(navigation && result.elements){
      observedTarget=result.elements.some(e=>e.clickable && e.label===navigation.text);
    }
    if(reached)return {executed:name,goalReached:true,done:true};
    if(result.content)return result;
    return {...result,atOrigin:returned,remainingMoves:maxMoves-moves,stalled};
  }
  async function finish(){
    stopped=true;channel.close();
    if(!uncertain && context!==initialContext){
      try{await api.invoke('switch_context',{id:initialContext});context=initialContext;}catch{uncertain=true;}
    }
    if(!uncertain && !reached){
      try{const view=await read();returned=valid(view)&&pageKey(view)===root;}catch{returned=false;}
    }
    return {uncertain,goalReached:reached,restored:!uncertain && returned,actions,tools:channel.events,denials:channel.denials,observations:frames.length};
  }
  async function start(){
    for(let attempt=0;attempt<5 && remaining()>1000;attempt++){
      let view;
      try{view=await read();}catch(error){if(uncertain || attempt===4)throw error;}
      if(view && valid(view)){remember(view);return root;}
      if(view?.blocked || view?.elements?.some(e=>protectedText(e.label) && !/^(拍照上传|未能识别到题目)$/.test(e.label)))
        throw Error('接管现场包含受保护控件');
      await delay(400);
    }
    throw Error('未能确认接管现场');
  }
  const canContinue=()=>!uncertain && !stopped && !reached && (!returned || !leftOrigin) && moves<maxMoves && stalled<5 &&
    remaining()>1000 && !channel.denials.length && channel.events.every(event=>event.ok || event.retryable);
  const progress=()=>({moves,observations:frames.length,stalled,goalReached:reached,uncertain});
  return {start,call,finish,canContinue,progress};
}
