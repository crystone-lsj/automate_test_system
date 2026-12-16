import { definitions, validate } from '../ios-mcp-server.mjs';
import { redact, orderTab } from '../ios-mcp-device.mjs';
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
export const sensitive = /去结算|取消订单|确认订单|添加选课单|加入选课单|诊断后|新增|修改|移除|签订|退款|购买|缴费|退费|报名|开通|订阅|兑换|领取|清空|解绑|更换|切换学员|切换学生|相机|拍摄|快门|照片|录像|录音|提交|重拍|拍照|支付|转账|扣款|付款|购买|下单|充值|删除|退出|注销|验证码|授权|登录|绑定|同意|隐私|密码|发送|保存|发布|上传|确认|确定|submit|retake|buy|pay|delete|confirm|sign\s*(out|in)|password|allow|send|upload|\[已隐藏\]/i;
const readTools = new Set(['get_native_elements','get_web_elements']);
const writes = new Set(['click_element','input_text','go_back','scroll_page','get_playback_progress']);
const clean = value => redact(value).replace(/\d{6,}/g,'[已隐藏]');

export function deviceChannel({ invoke, info={}, initialContext='NATIVE_APP', maxCalls=24, maxActions=5, authorize=()=>true }) {
  const events=[];
  let context=initialContext, views=new Set(), snapshot, busy=false, stopped=false, changes=0;
  const deny = reason => ({error:reason});
  async function call(name,args={},signal) {
    if (stopped || signal?.aborted || events.length>=maxCalls) return deny('会话已结束或工具调用次数已达上限');
    if (busy) return deny('设备正在执行另一条命令，请按顺序调用');
    if (!exposed.has(name)) return deny('当前会话无权使用该工具');
    try {validate(name,args);} catch {return deny('参数无效');}
    const event={tool:name,ok:false};events.push(event);
    busy=true;
    try {
      if (!await authorize(name,args,context) || signal?.aborted || stopped) return deny('操作超出本次授权范围');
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
        if (!el || (name==='click_element'?!el.clickable:!el.search))return deny('目标不可操作或已过期，请重新观察');
        if(name==='input_text' && (clean(args.text)!==args.text || sensitive.test(args.text)))return deny('仅支持普通搜索词');
      }
      if (writes.has(name))changes++;
      snapshot=undefined;
      const result=await invoke(name,args);
      if (name==='switch_context')context=result.context;
      if (readTools.has(name)) {
        if(result.blocked)return deny('当前页面未处于可操作状态');
        const elements=result.elements.slice(0,100).map(el=>{
          const label=clean(el.label), hint=clean(el.context);
          const forbidden=sensitive.test(`${label} ${hint}`) && !(orderTab(label) && !hint && !el.dialog);
          return {id:el.id,role:el.role,label,clickable:!!el.clickable&&!forbidden,...(hint?{context:hint}:{}),...(el.search&&!forbidden?{search:true}:{})};
        });
        snapshot=new Map(elements.map(e=>[e.id,e]));event.ok=true;event.count=elements.length;
        return {context:result.surface,visible:result.total,elements};
      }
      event.ok=true;
      if (name==='verify_step'||name==='wait_for_element') {event.matched=!!result.matched;return {matched:event.matched};}
      if(name==='get_playback_progress')return {detected:result.detected!==false,currentSeconds:result.currentSeconds,durationSeconds:result.durationSeconds};
      return {executed:name,context,observeAgain:true,...(result?.goalReached?{goalReached:true}:{})};
    } catch {
      if (writes.has(name)||name==='switch_context') stopped=true;
      return deny(stopped?'设备操作结果不确定，本轮已停止':'设备读取失败');
    } finally {busy=false;}
  }
  return {call,events,close(){stopped=true;snapshot=undefined;}};
}
