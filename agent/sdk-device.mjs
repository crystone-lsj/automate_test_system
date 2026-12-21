import { definitions, validate } from '../ios-mcp-server.mjs';
import { redact } from '../ios-mcp-device.mjs';
import { layoutImage } from './layout.mjs';

// The host owns the driver lifecycle. A borrowed session cannot be restarted, lent, or closed by the model.
const exposed = new Set(['get_device_info','get_native_elements','get_webviews','switch_context','get_web_elements',
  'get_screenshot','get_playback_progress','click_element','scroll_page','input_text','wait_for_element','go_back','verify_step']);
export const deviceDefinitions = definitions.filter(tool=>exposed.has(tool.name)).map(tool=>{
  const description = {
    get_screenshot:'返回当前可见控件的脱敏布局图，不包含截图原始像素。',
    verify_step:'查询目标文字。只有宿主的独立断言可以确定任务是否完成。',
    click_element:'按刚刚读取的元素 ID 点击唯一的非敏感控件。点击后需要重新读取页面。',
  }[tool.name] ?? tool.description;
  return {...tool,description};
});
export { sensitive } from './action-policy.mjs';
import { sensitive, actionPolicy } from './action-policy.mjs';
const readTools = new Set(['get_native_elements','get_web_elements']);
const writes = new Set(['click_element','input_text','go_back','scroll_page','get_playback_progress']);
const clean = value => redact(value).replace(/\d{6,}/g,'[已隐藏]');

export function deviceChannel({ grants=[],invoke, info={}, initialContext='NATIVE_APP', maxCalls=24, maxActions=5, authorize=()=>true }) {
  const events=[],denials=[];
  let context=initialContext, views=new Set(), snapshot, busy=false, stopped=false, changes=0;
  function block(tool,reason,level){
    if(denials.length<maxCalls)denials.push({tool:exposed.has(tool)?tool:'unsupported',reason,level});
    return {error:reason};
  }
  async function call(name,args={},signal) {
    const deny=reason=>({error:reason});
    if (stopped || signal?.aborted || events.length>=maxCalls) return deny('会话已结束或工具调用次数已达上限');
    if (busy) return deny('设备正在执行另一条命令，请按顺序调用');
    if (!exposed.has(name)) return block(name,'工具未授权');
    try {validate(name,args);} catch {return deny('参数无效');}
    const event={tool:name,ok:false};events.push(event);
    busy=true;
    try {
      if (!await authorize(name,args,context))return block(name,'操作超出本次授权范围');
      if(signal?.aborted || stopped)return deny('会话已结束');
      if (writes.has(name) && changes>=maxActions) return deny('已达设备操作上限');
      if (name==='get_device_info') {event.ok=true;return {type:info.type,os:info.os};}
      if (name==='get_webviews') {
        const result=await invoke(name,args);
        views=new Set(result.webviews.map(v=>v.id));event.ok=true;
        return {context,webviews:result.webviews.map(v=>({id:v.id,title:clean(v.title),page:clean(v.url?.split(/[?#]/)[0].split('/').pop())}))};
      }
      if (name==='switch_context' && args.id!=='NATIVE_APP' && !views.has(args.id)) return deny('请先读取最新的 WebView 列表');
      if (name==='get_screenshot') {
        snapshot=undefined;
        const data=await invoke(context==='NATIVE_APP'?'get_native_elements':'get_web_elements',{});
        if (data.blocked) return deny('受保护页面');
        const image=layoutImage(data.elements);if (!image) return deny('没有可用的布局信息');
        event.ok=true;return {content:[{type:'image',mimeType:'image/png',data:image.toString('base64')}]};
      }
      if (name==='click_element'||name==='input_text') {
        const el=snapshot?.get(args.id);
        if(el && snapshot.levels?.has(args.id))return block(name,'控件不在授权范围',snapshot.levels.get(args.id));
        if (!el || (name==='click_element'?!el.clickable:!el.search))return deny('目标不可操作或已过期，请重新观察');
        if(name==='input_text' && (clean(args.text)!==args.text || sensitive.test(args.text)))return block(name,'仅支持普通搜索词');
      }
      if (writes.has(name))changes++;
      snapshot=undefined;
      const result=await invoke(name,args);
      if (name==='switch_context')context=result.context;
      if (readTools.has(name) || result.nextView) {
        const view=result.nextView??result;
        if(view.blocked)return deny('当前页面未处于可操作状态');
        const levels=new Map();
        const elements=view.elements.slice(0,100).map(el=>{
          const label=clean(el.label), hint=clean(el.context);
          const policy=actionPolicy({...el,label,context:hint},grants);
          const forbidden=!policy.allowed;
          if(forbidden)levels.set(el.id,policy.level);
          return {id:el.id,role:el.role,label,clickable:!!el.clickable&&!forbidden,...(hint?{context:hint}:{}),...(el.search&&!forbidden?{search:true}:{})};
        });
        snapshot=new Map(elements.map(e=>[e.id,e]));snapshot.levels=levels;event.ok=true;event.count=elements.length;
        return {context:view.surface,visible:view.total,elements,...(result.nextView?{executed:name,observeAgain:false}:{})};
      }
      event.ok=true;
      if (name==='verify_step'||name==='wait_for_element') {event.matched=!!result.matched;return {matched:event.matched};}
      if(name==='get_playback_progress')return {detected:result.detected!==false,currentSeconds:result.currentSeconds,durationSeconds:result.durationSeconds};
      return {executed:name,context,observeAgain:true,...(result?.goalReached?{goalReached:true}:{})};
    } catch(error) {
      if(error.code==='DEVICE_PRECHECK'){
        event.retryable=true;
        if(writes.has(name))changes--;
        return deny(error.message);
      }
      if (writes.has(name)||name==='switch_context') stopped=true;
      return deny(stopped?'设备操作结果不确定，本轮已停止':'设备读取失败');
    } finally {busy=false;}
  }
  return {call,events,denials,close(){stopped=true;snapshot=undefined;}};
}
