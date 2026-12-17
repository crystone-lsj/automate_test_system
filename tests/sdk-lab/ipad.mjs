import { execFile } from 'node:child_process';
import { randomUUID } from 'node:crypto';
import { mkdir, rmdir } from 'node:fs/promises';
import { resolve,join } from 'node:path';
import { setTimeout as delay } from 'node:timers/promises';
import { promisify } from 'node:util';
import assert from 'node:assert/strict';
import { bundleId,createDriver,request,wiredDevices } from '../../ios-device-session.mjs';
import { deviceTools } from '../../ios-mcp-device.mjs';

// A temporary isolated WebView region. The SDK never sees the host page's nodes or URLs.
export async function prepare({folder,labels,target,complete,heading,onStage=()=>{},navigationLab=false}) {
  onStage('识别 USB iPad');
  const devices=await wiredDevices();
  assert.equal(devices.length,1,'需要唯一一台 USB iPad');
  const [d]=devices;
  assert.equal(d.hardwareProperties.deviceType,'iPad');
  const tools=resolve('.ios-smoke-tools');
  const lock=join(tools,'one-click.lock');
  const driver=createDriver(tools);
  let session,webview,mounted=false;
  const root=`sdk-lab-${randomUUID()}`;
  const req=(method,path,body,timeout=15000)=>request(method,`/session/${session}${path}`,body,timeout);
  const js=(script,...args)=>req('POST','/execute/sync',{script,args:[root,...args]});
  const select=id=>req('POST','/context',{name:id},20000);
  const close=async()=>{
    try {
      if(mounted){
        try {await select(webview);await js('document.getElementById(arguments[0])?.remove();');}
        catch {await req('POST','/execute/sync',{script:'mobile: terminateApp',args:[{bundleId}]}).catch(()=>{});}
      }
    } finally {try {await driver.stop();}finally{await rmdir(lock);}}
  };
  onStage('获取设备控制权');
  await mkdir(lock);
  try {
    onStage('启动已安装的学什么');
    await promisify(execFile)('/usr/bin/xcrun',['devicectl','device','process','launch','--device',d.hardwareProperties.udid,'--terminate-existing',bundleId,'--quiet'],{timeout:35000});
    session=await driver.start({deviceId:d.hardwareProperties.udid,onStage});
    onStage('检查学习页签');
    const api=deviceTools({folder,session,agentOnly:true,isolatedRoot:root});
    let opened=false;
    for(let i=0;i<10;i++) {
      const data=await api.invoke('get_native_elements',{filter:'学习'});
      if(navigationLab && i===4 && !data.blocked && !data.elements.length){
        const screen=await api.invoke('get_native_elements',{});
        if(!screen.blocked && screen.total===0 && !(await api.invoke('get_webviews')).webviews.length){
          onStage('启动后无可见控件及 WebView，重启一次');
          for(const script of ['mobile: terminateApp','mobile: launchApp'])await req('POST','/execute/sync',{script,args:[{bundleId}]});
          await delay(2500);
          continue;
        }
      }
      const tabs=data.elements.filter(e=>e.label==='学习'&&e.role==='Button'&&e.clickable);
      if(!data.blocked && tabs.length===1){await api.invoke('click_element',{id:tabs[0].id});opened=true;break;}
      await delay(350);
    }
    assert.ok(opened,'未找到唯一可用的学习页签，未进行登录或授权操作');
    onStage('获取学习 WebView');
    for(let i=0;i<10;i++) {
      const views=(await api.invoke('get_webviews')).webviews.filter(v=>v.url.endsWith('/learningIndex'));
      if(views.length===1){webview=views[0].id;break;}
      await delay(500);
    }
    assert.ok(webview,'未找到可检查的 WebView');
    onStage('挂载 iPad 临时测试区');
    await select(webview);
    mounted=true;
    await js(`
      const [id,labels,target,complete,heading]=arguments;
      const region=document.createElement('div');region.id=id;
      region.style.cssText='position:fixed;inset:0;z-index:2147483647;background:#f5f7fc;padding:20vh 12vw;color:#181b20';
      const caption=document.createElement('h2');caption.textContent=heading;region.append(caption);
      for (const label of labels){
        const button=document.createElement('button');button.type='button';button.textContent=label;
        button.style.cssText='display:block;font-size:22px;color:white;background:#305abd;padding:18px 44px;width:100%;margin-top:20px';
        button.addEventListener('click',e=>{
          e.preventDefault();e.stopPropagation();region.dataset.picked=label;
          const result=document.createElement('h2');result.textContent=label===target?complete:'目标不匹配';region.replaceChildren(result);
        });region.append(button);
      }
      document.body.append(region);
    `,labels,target,complete,heading);
    if(navigationLab) return {close,js,webview,session,root};
    await select('NATIVE_APP');
    console.log('iPad 临时测试区已挂载');
    const labText = new Set([heading,...labels,complete,'目标不匹配']);
    const visibleLabIds = new Set();
    return {close,info:{type:'iPad',os:d.deviceProperties.osVersionNumber},
      authorize(name,args,context){
        if(name==='switch_context')return args.id===webview || args.id==='NATIVE_APP';
        if(name==='click_element')return visibleLabIds.has(args.id);
        if(name==='get_web_elements')return context===webview;
        return ['get_webviews','get_device_info','get_native_elements','get_screenshot','wait_for_element','verify_step'].includes(name);
      },
      async invoke(name,args){
        visibleLabIds.clear();
        const result=await api.invoke(name,args);
        if(name==='get_webviews')return {context:result.context,webviews:result.webviews.filter(v=>v.id===webview).map(v=>({id:v.id,title:'Lab',url:'/lab'}))};
        if(result.elements){
          const elements=result.elements.filter(e=>labText.has(e.label)).map(({context:ignored,...e})=>{
            const clickable=e.clickable && labels.includes(e.label) && /^(Button|button|StaticText)$/.test(e.role);
            if(clickable)visibleLabIds.add(e.id);
            return {...e,clickable};
          });
          return {surface:result.surface,blocked:result.blocked,matched:elements.length>0,total:elements.length,elements};
        }
        if(name==='verify_step'||name==='wait_for_element')return {matched:false};
        return result;
      },
      async verify(){
        await select(webview);
        return await js('const el=document.getElementById(arguments[0]);return el?.dataset.picked===arguments[1] && el.innerText.trim()===arguments[2];',target,complete);
      }};
  } catch(error){await close();throw error;}
}
