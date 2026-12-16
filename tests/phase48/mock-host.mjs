// Loaded in the integration-test child process only. Never connect to WDA or a gateway.
import {registerHooks} from 'node:module';
import assert from 'node:assert/strict';
const bundleId='com.student.learnwhat';
const xml=(role,label)=>`<XCUIElementType${role} visible="true" label="${label}" x="30" y="50" width="120" height="48"/>`;
const tree=xml('Application','学什么')+xml('StaticText','我的订单')+xml('StaticText','待付款')+xml('Button','去选课')+xml('StaticText','去选课');
let clicked=false;
const host={bundleId,wdaPort:8100,
  wiredDevices:async()=>[{hardwareProperties:{udid:'fake',deviceType:'模拟 iPad'},deviceProperties:{osVersionNumber:'mock'}}],
  createDriver:()=>({start:async()=> 'mock',alive:()=>true,stop:async()=>{},log:()=>[]}),
  async request(method,path,body){
    if(path.endsWith('/source'))return tree;
    if(path.endsWith('/context'))return;
    if(path.endsWith('/elements'))return [{'element-6066-11e4-a52e-4f735466cecf':'entry'}];
    if(path.endsWith('/element/entry/click'))return;
    if(body?.script==='mobile: listApps')return {[bundleId]:{CFBundleShortVersionString:'test',CFBundleVersion:'1'}};
    if(body?.script==='mobile: activeAppInfo')return {bundleId};
    if(body?.script==='mobile: getContexts')return clicked?[{id:'WEBVIEW_1',url:'https://example.invalid/parent/classList'}]:[];
    if(['mobile: launchApp','mobile: terminateApp'].includes(body?.script)){clicked=false;return;}
    throw Error(`unexpected mock command ${method} ${path}`);
  },
  localVision:()=>async()=>['我的订单','待付款','您还没有待付款订单','去选课'].map(label=>({label,confidence:1})),
  readRecoveryConfig:async()=>({model:'mock',key:'mock',baseUrl:'https://example.invalid'}),
  async sdkSession({device}){
    if(!device){
      assert.equal(process.env.IOS_CODEX_MODE,'agent');
      console.log('MOCK_SESSION_OPEN');
      return {async close(){console.log('MOCK_SESSION_CLOSE');},async decide({planning,summary}){
        assert.equal(planning,true);
        const action=summary.phase==='suite'?summary.actions[1]:summary.actions[0];
        return {action,tokens:11,inputTokens:9,outputTokens:2};
      }};
    }
    assert.notEqual(process.env.IOS_TRACE_OFFLINE,'1');
    return {close:async()=>{},async run({verify}){
      const data=await device.call('get_native_elements');
      const target=data.elements.find(e=>e.clickable&&e.label==='去选课');assert.ok(target);
      assert.ok((await device.call('scroll_page',{direction:'down'})).error);
      await device.call('click_element',{id:target.id});
      return {verified:await verify(),tokens:13,inputTokens:10,outputTokens:3};
    }};
  },
  decisionProvider:()=>{throw Error('unexpected diagnostic');},
};
globalThis.mockHost=host;
globalThis.fetch=async(url,options)=>{
  assert.ok(url.startsWith('http://127.0.0.1:8100/'));
  let value;
  if(url.endsWith('/wda/activeAppInfo'))value={bundleId};
  else if(url.endsWith('/status'))value={};
  else if(url.endsWith('/source'))value=tree;
  else if(url.endsWith('/wda/tap')){assert.equal(options.method,'POST');clicked=true;}
  else throw Error('unexpected request');
  return {ok:true,json:async()=>({value,sessionId:'mock'})};
};
const mocks={'/ios-device-session.mjs':'bundleId,wdaPort,wiredDevices,createDriver,request','/locator/vision.mjs':'localVision',
  '/agent/provider.mjs':'sdkSession,decisionProvider','/ios-stall-recovery.mjs':'readRecoveryConfig'};
registerHooks({load(url,context,next){
  const match=Object.keys(mocks).find(s=>url.endsWith(s));
  if(match)return {format:'module',shortCircuit:true,source:`export const {${mocks[match]}}=globalThis.mockHost;`};
  return next(url,context);
}});
