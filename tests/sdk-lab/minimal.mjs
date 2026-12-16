// No business scripts, account, real device or paid model are required for the default run.
import { strict as assert } from 'node:assert';
import { randomInt,randomBytes } from 'node:crypto';
import { mkdir,mkdtemp,writeFile } from 'node:fs/promises';
import { resolve,join } from 'node:path';
import { deviceChannel,deviceDefinitions } from '../../agent/sdk-device.mjs';
import { sdkSession } from '../../agent/provider.mjs';
import { deviceTools, redact } from '../../ios-mcp-device.mjs';
import { bundleId } from '../../ios-device-session.mjs';
import { loadCodex } from '../../agent/sdk-runtime.mjs';
import { readRecoveryConfig } from '../../ios-stall-recovery.mjs';
import { loopback } from './loopback.mjs';

const live=process.argv.includes('--ipad');
const blind=process.argv.includes('--goal-only');
const network=process.argv.includes('--gateway');
const cfg=network ? await readRecoveryConfig('.ios-smoke-tools') : {model:'gpt-6-sol',baseUrl:'https://offline.invalid/v1',key:'synthetic'};
const token=()=>randomBytes(2).toString('hex').toUpperCase();
const labels=['松石','珊瑚','月白'].map(name=>`${name}-${token()}`);
const target=labels[randomInt(labels.length)];
const complete=`查验成功-${token()}`;
const heading=blind?`请选中与 ${target} 完全一致的色卡`:'SDK 设备工具验证';
const read=live?'get_web_elements':'get_native_elements';
await mkdir('reports',{recursive:true});
const folder=await mkdtemp(resolve('reports/sdk-lab-'));
console.log('隔离实验目录',folder);
function simulator() {
  let selected;
  const api=deviceTools({folder,session:'mock',agentOnly:true,wdaFetch:async (url,options)=>{
    let value;
    if (url.endsWith('/activeAppInfo')) value={bundleId};
    else if(url.endsWith('/source')) value=(blind&&!selected?`<XCUIElementTypeStaticText visible="true" label="${heading}" x="10" y="10" width="306" height="32"/>`:'')+(selected?[selected===target?complete:'目标不匹配']:labels).map((label,i)=>
      `<XCUIElementTypeButton visible="true" enabled="true" label="${label}" x="40" y="${100+80*i}" width="150" height="42"/>`).join('');
    else if(url.endsWith('/tap')) selected=labels[(JSON.parse(options.body).y-121)/80];
    else if(!url.endsWith('/status')) throw Error('模拟设备不支持该操作');
    return {ok:true,json:async()=>({sessionId:'local',value})};
  }});
  return {invoke:api.invoke,info:{type:'mock',os:'offline'},verify:async()=>selected===target,close:async()=>{}};
}
const jsCall=(name,args)=>({code:`text((await tools.mcp__ios_device__${name}(${JSON.stringify(args)})).content[0].text)`});
let server,device,sdk,channel;
const started=Date.now();
let stage='检查测试配置';
const onStage=value=>{stage=value;console.log(`[准备] ${value}`);};
try {
  assert.ok(cfg.key,'请先配置测试网关');
  let SDK;
  if (!network) {
    onStage('启动本地模拟服务');
    const RealSDK=await loadCodex();
    server=await loopback((data,i)=>{
      if(i===1) return jsCall(live?'get_webviews':read,{});
      const response=data.input.filter(m=>m.type.endsWith('call_output')).at(-1)?.output;
      const value=JSON.parse(response.at(-1).text);
      if(live && i===2) return jsCall('switch_context',{id:value.webviews[0].id});
      if(live && i===3) return jsCall(read,{});
      const n=i-(live?2:0);
      if(n===2){
        const requested=blind ? value.elements.find(e=>e.label.startsWith('请选中'))?.label.split(' ')[1] : target;
        return jsCall('click_element',{id:value.elements.find(el=>el.label===requested).id});
      }
      if(n===3)return jsCall('verify_step',{text:blind?'查验成功':complete});
      return {text:'OK'};
    });
    SDK=class extends RealSDK {constructor(options){options.config.model_providers.test_gateway.base_url=server.url;super(options);}};
  }
  device=live ? await (await import('./ipad.mjs')).prepare({folder,labels,target,complete,heading,onStage}) : simulator();
  channel=deviceChannel({...device,maxActions:1});
  onStage('初始化 Codex SDK 和 MCP');
  sdk=await sdkSession({...cfg,device:channel,Codex:SDK});
  const goal=blind ? `Complete the color matching exercise displayed in the ${live?'Lab WebView':'native simulator'}. The requested color code is only on the screen. The success text starts with 查验成功. Verify that outcome with the device before finishing.` : `The test is in ${live?'the isolated Lab WebView. Discover its id with get_webviews and select it with switch_context':'a simulated native iOS screen'}. Read visible elements with ${read}({}). Find the button containing ${target}. Click that exact button once using its observed id. Check the result with verify_step({text:"${complete}"}). Stop immediately after verification.`;
  if (blind) assert.ok(!goal.includes(target)&&!goal.includes(complete),'目标或校验码泄露到了任务描述');
  onStage(network?'真实网关决策与设备验证':'离线工具调用与设备验证');
  const runStart=Date.now();
  const outcome=await sdk.run({goal,verify:device.verify,signal:AbortSignal.timeout(90000)});
  console.log('模型回合',outcome.tokens??'未知','tokens');
  assert.equal(outcome.verified,true,'本地断言未通过');
  assert.ok(outcome.events.some(e=>['get_native_elements','get_web_elements'].includes(e.tool)&&e.ok&&e.count>0));
  assert.equal(outcome.events.filter(e=>e.tool==='click_element'&&e.ok).length,1);
  const afterClick=outcome.events.slice(outcome.events.findIndex(e=>e.tool==='click_element'&&e.ok)+1);
  assert.ok(afterClick.some(e=>e.matched || (blind && ['get_web_elements','get_native_elements'].includes(e.tool)&&e.ok&&e.count>0)),'未复核新页面');
  const result={goalOnly:blind,mode:network?'gateway':'local-simulated-model',device:live?'iPad':'simulator',model:network?cfg.model:undefined,
    toolCount:deviceDefinitions.length,verified:true,events:outcome.events,tokens:network?outcome.tokens:null,turnMs:Date.now()-runStart,elapsedMs:Date.now()-started};
  await writeFile(join(folder,'result.json'),JSON.stringify(result,null,2));
  console.log('PASS',JSON.stringify(result));
} catch (error) {
  const message=redact(String(error.message).replaceAll(cfg.key||'\0','[hidden]').replace(/Bearer\s+\S+/gi,'Bearer [hidden]').replace(/\b[\da-f]{8}-[\da-f-]{12,}\b/gi,'[设备]'));
  const code=error.cause?.code ?? error.code ?? error.name;
  const failure={verified:false,stage,node:process.version,code,message,events:channel?.events??[],elapsedMs:Date.now()-started};
  console.error(`FAIL [${stage}] ${message} (${code})`);
  await writeFile(join(folder,'failure.json'),JSON.stringify(failure,null,2),{mode:0o600});
  process.exitCode=1;
} finally {
  try {await sdk?.close();} finally {server?.close();await device?.close();}
}
