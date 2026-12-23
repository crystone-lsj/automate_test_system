import { join, dirname } from 'node:path';
import { fileURLToPath } from 'node:url';
import { mkdir, rmdir } from 'node:fs/promises';
import { createDriver, wiredDevices } from './ios-device-session.mjs';
import { deviceTools, redact } from './ios-mcp-device.mjs';
import { attachDevice } from './ios-mcp-bridge.mjs';

const root = dirname(fileURLToPath(import.meta.url));
const tools = join(root,'.ios-smoke-tools');
const lock = join(tools,'one-click.lock');
const str={type:'string',minLength:1,maxLength:150};
const flag={type:'boolean'};
const readOnly = new Set(['get_device_info','get_screenshot','get_native_elements','get_webviews','get_web_elements','wait_for_element','verify_step']);
const tool=(name,description,properties={},required=[])=>({name,description,
  annotations:{readOnlyHint:readOnly.has(name),destructiveHint:false,openWorldHint:false},inputSchema:{type:'object',properties,required,additionalProperties:false}});
export const definitions=[
  tool('get_device_info','读取 USB 连接的 iPhone 或 iPad 类型和系统版本。'),
  tool('start_test_session','启动独占的 Appium 和 WDA 会话。使用已安装的学什么，完成后务必 end_test_session。'),
  tool('attach_test_session','借用本机运行器的闲置真机会话。仅在终端用例菜单等待时可连接。'),
  tool('launch_app','将已安装的学什么切换至前台。需要从首页重新开始时传 restart=true。',{restart:flag}),
  tool('get_screenshot','通过 WDA 获取当前学什么画面的 PNG。仅在控件信息不足时使用。'),
  tool('get_native_elements','读取当前 iOS 可见控件，返回本轮有效的元素 ID。可按文本过滤。',{filter:str}),
  tool('get_playback_progress','读取当前讲解视频的播放进度和时长，已识别的播放器隐藏控件时自动唤出控制栏。'),
  tool('get_webviews','列出学什么的 H5 上下文、标题和去掉参数的路径。'),
  tool('switch_context','切换到 get_webviews 返回的 id 或 NATIVE_APP。',{id:str},['id']),
  tool('get_web_elements','读取当前 H5 可见元素，可按文本或所在卡片过滤。',{filter:str}),
  tool('click_element','点击最近一次观察得到的可点击元素。操作后重新观察；被测 App 内的业务写入也可由 Agent 执行。',{id:str},['id']),
  tool('scroll_page','滚动当前原生页面或 H5 列表。down 向列表底部，up 向顶部。',{direction:{type:'string',enum:['up','down']}},['direction']),
  tool('wait_for_element','等待当前上下文出现指定文字。native 为真时直接读取 WDA。',{text:str,native:flag,timeoutMs:{type:'integer',minimum:100,maximum:20000}},['text']),
  tool('go_back','点击唯一可见的原生返回按钮。'),
  tool('input_text','仅在 H5 搜索框输入普通测试关键词。',{id:str,text:str},['id','text']),
  tool('verify_step','只读验证当前界面是否出现指定目标文本，返回匹配控件，成功时保存前序操作片段并返回 segment，不改变业务断言。',{text:str,native:flag},['text']),
  tool('replay_segment','在相同起始页面本地回放 verify_step 保存的片段，重新定位并核验目标。搜索时需传 keyword。',{id:str,keyword:str},['id']),
  tool('end_test_session','释放本机真机控制权。独立会话关闭驱动，借用会话归还终端。'),
];

export function validate(name,args) {
  const schema=definitions.find(item=>item.name===name)?.inputSchema;
  if (!schema || !args || typeof args!=='object'||Array.isArray(args)||schema.required.some(k=>!Object.hasOwn(args,k))) throw new Error('工具名称或必填参数无效');
  for(const [key,v] of Object.entries(args)) {
    const p=Object.hasOwn(schema.properties,key) && schema.properties[key];
    if(!p || (p.enum&&!p.enum.includes(v)) || (p.type==='integer' ? !Number.isInteger(v)||v<p.minimum||v>p.maximum : typeof v!==p.type)
      || (p.type==='string' && (!v.trim()||v.length>p.maxLength))) throw new Error('无效的工具参数');
  }
}

export function controller() {
  let active, timer;
  const release=async()=>{
    clearTimeout(timer);
    const old=active;active=undefined;
    if(old) await old.close();
    return {released:true};
  };
  async function start() {
    const devices=await wiredDevices();
    if(devices.length!==1) throw new Error('请只连接并解锁一台测试 iPhone 或 iPad。');
    const device=devices[0];
    const driver=createDriver(tools, (...args)=>console.error(...args));
    await mkdir(tools,{recursive:true});
    try {await mkdir(lock);}catch(e){if(e.code!=='EEXIST')throw e;throw new Error('已有测试正在运行，请用 attach_test_session 接入空闲会话。');}
    let stalled=false;
    const close=async()=>{try {await driver.stop(stalled);}finally{await rmdir(lock);}};
    try {
      const session=await driver.start({deviceId:device.hardwareProperties.udid});
      const api=deviceTools({session,caseRepo:process.env.IOS_TEST_CASE_REPO || join(root,'学什么测试用例仓库'),folder:join(root,'reports','mcp'),onTimeout:()=>{stalled=true;}});
      active={close,invoke:api.invoke};
      return {started:true,device:device.hardwareProperties.deviceType,trace:api.trace};
    }catch(e){await close().catch(()=>{});throw e;}
  }
  return {release,async call(name,args={}) {
    validate(name,args);
    clearTimeout(timer);
    try {
      if(name==='get_device_info') return {session:!!active,devices:(await wiredDevices()).map(d=>({type:d.hardwareProperties.deviceType,os:d.deviceProperties.osVersionNumber,transport:'USB'}))};
      if(name==='end_test_session') return await release();
      if(name==='start_test_session'||name==='attach_test_session') {
        if(active)throw new Error('当前客户端已有会话');
        if(name==='start_test_session') return await start();
        active=await attachDevice(tools);
        return active.info;
      }
      if(!active) throw new Error('先使用 start_test_session 或 attach_test_session。');
      return await active.invoke(name,args);
    } finally {if(active)timer=setTimeout(()=>release().catch(()=>{}),300000).unref();}
  }};
}
export function friendlyError(error) {
  return redact(String(error.message).replace(/\b[0-9A-Fa-f]{8}-[0-9A-Fa-f-]{12,}/g,'[设备]')).replace(/\?.*$/,'');
}
