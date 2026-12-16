import {spawn} from 'node:child_process';
import {mkdtemp,rm} from 'node:fs/promises';
import {tmpdir,homedir} from 'node:os';
import {join} from 'node:path';
import {createInterface} from 'node:readline';
import {setTimeout as delay} from 'node:timers/promises';
import {codexPath} from '../agent/sdk-runtime.mjs';
import {hash,remote} from './profile.mjs';
import {clean,fetchDesign} from './readers.mjs';

const methods=new Map([['metadata','get_metadata'],['context','get_design_context'],['variables','get_variable_defs'],['screenshot','get_screenshot']]);
const allowed=[...methods.values(),'whoami'];
const failure=code=>Object.assign(Error(code),{code});
export const descriptions={
  login:'Figma MCP 未登录，请在 Codex 中连接 Figma 或执行 codex mcp login figma',
  unavailable:'无法连接 Figma MCP，请检查网络和 Codex CLI',
  unsupported:'当前 Codex CLI 或 Figma MCP 缺少所需的只读工具',
  denied:'当前账号无文件权限或节点不存在',
  quota:'Figma MCP 已限流，请稍后重试',
  noNode:'请粘贴包含 node-id 的 Figma 节点链接',
  invalid:'设计稿地址无效',empty:'未返回可用的设计内容',timeout:'Figma MCP 请求超时',
};
function classify(text){
  if(/rate.limit|too many|quota|429|usage limit|plan limit/i.test(text))return 'quota';
  if(/401|authenticate|unauthorized|not logged|oauth|login required/i.test(text))return 'login';
  if(/403|404|permission|denied|not found|access|invalid node/i.test(text))return 'denied';
  return 'unavailable';
}
export function figmaTarget(input){
  const checked=remote(input);
  if(checked.kind!=='figma')throw failure('invalid');
  const url=new URL(checked.url),fileKey=url.pathname.split('/')[2];
  if(url.protocol!=='https:' || url.port || !/^[\w-]+$/.test(fileKey))throw failure('invalid');
  const nodeId=url.searchParams.get('node-id')?.replace('-',':');
  if(nodeId&&!/^\d+:\d+$/.test(nodeId))throw failure('invalid');
  return {fileKey,...(nodeId?{nodeId}:{})};
}

// The Codex CLI owns OAuth. A fresh home has no project configuration, API key,
// user plugins or model turns. The process can address only the official origin.
export async function connectFigma(){
  const dir=await mkdtemp(join(tmpdir(),'ios-figma-'));
  const proc=spawn(codexPath(),['app-server','--stdio','-c','mcp_servers.figma.url="https://mcp.figma.com/mcp"',
    '-c',`mcp_servers.figma.enabled_tools=${JSON.stringify(allowed)}`],{cwd:dir,stdio:['pipe','pipe','ignore'],
    env:{HOME:homedir(),CODEX_HOME:dir,PATH:process.env.PATH,TMPDIR:dir}});
  const pending=new Map();let sequence=0,closed=false;
  const stopped=new Promise(resolve=>proc.once('close',resolve));
  function abort(){closed=true;for(const request of pending.values())request.reject(failure('unavailable'));pending.clear();}
  proc.on('error',abort);proc.stdin.on('error',abort);proc.on('close',abort);
  const send=message=>proc.stdin.write(JSON.stringify(message)+'\n');
  const lines=createInterface({input:proc.stdout});
  lines.on('line',line=>{
    let msg;try{msg=JSON.parse(line);}catch{return;}
    if(msg.method){
      if(msg.id!=null)send({id:msg.id,error:{code:-32601,message:'Unsupported request'}});
      return;
    }
    const p=pending.get(msg.id);if(!p)return;pending.delete(msg.id);
    if(msg.error)p.reject(failure(msg.error.code===-32601?'unsupported':classify(msg.error.message)));
    else p.resolve(msg.result);
  });
  function call(method,params,timeout=12000){
    if(closed)return Promise.reject(failure('unavailable'));
    const id=++sequence;
    const timer=setTimeout(()=>{pending.get(id)?.reject(failure('timeout'));pending.delete(id);},timeout);
    return new Promise((resolve,reject)=>{pending.set(id,{resolve,reject});send({method,params,id});}).finally(()=>clearTimeout(timer));
  }
  async function close(){
    abort();lines.close();proc.stdin.end();
    if(await Promise.race([stopped.then(()=>false),delay(500,true,{ref:false})])){proc.kill('SIGKILL');await stopped;}
    await rm(dir,{recursive:true,force:true});
  }
  try{
    await call('initialize',{clientInfo:{name:'ios_design_reader',version:'1'},capabilities:{experimentalApi:true}});
    send({method:'initialized',params:{}});
    const {thread}=await call('thread/start',{cwd:dir,ephemeral:true,sandbox:'read-only',approvalPolicy:'never'});
    const {data}=await call('mcpServerStatus/list',{threadId:thread.id,serverName:'figma'});
    const server=data.find(s=>s.name==='figma');
    if(!server||server.httpOrigin!=='https://mcp.figma.com')throw failure('unsupported');
    if(server.authStatus==='notLoggedIn'||server.runtimeStatus==='authenticationRequired')throw failure('login');
    if(server.runtimeStatus!=='connected')throw failure('unavailable');
    return {close,async read(tool,args){
      if(!allowed.includes(tool)||!server.tools[tool])throw failure('unsupported');
      const result=await call('mcpServer/tool/call',{threadId:thread.id,server:'figma',tool,arguments:args},18000);
      if(result.isError)throw failure(classify(result.content?.[0]?.text));
      return result.content;
    }};
  }catch(error){await close();throw error;}
}

export function figmaReader({connect=connectFigma,rest=fetchDesign,token=process.env.FIGMA_TOKEN}={}){
  let session;
  const cache=new Map();
  async function read(url,mode='metadata'){
    const args=figmaTarget(url),tool=methods.get(mode);
    if(!tool)throw failure('unsupported');
    if(mode!=='metadata'&&!args.nodeId)throw failure('noNode');
    const key=hash(JSON.stringify([mode,args]));
    if(cache.has(key))return cache.get(key);
    let result;
    try{
      session??=Promise.resolve().then(connect);
      if(mode==='context')Object.assign(args,{excludeScreenshot:true,disableCodeConnect:true});
      if(mode==='screenshot')Object.assign(args,{maxDimension:1200,enableBase64Response:true});
      const content=await (await session).read(tool,args);
      if(mode==='screenshot'){
        const part=content.find(c=>c.type==='image'&&['image/png','image/jpeg'].includes(c.mimeType));
        if(!part?.data || part.data.length>8*1024*1024 || !/^(iVBORw0KGgo|\/9j\/)/.test(part.data))throw failure('empty');
        result={image:{type:'image',mimeType:part.mimeType,data:part.data}};
      }else{
        const text=content.filter(c=>c.type==='text' && !/^\s*(IMPORTANT:|NOTE:|After you call)/i.test(c.text)).map(c=>c.text).join('\n').trim();
        if(!text)throw failure('empty');
        result={text:text.slice(0,1024*1024),revision:hash(text)};
      }
      result.via='MCP';
    }catch(error){
      if(!token || mode!=='metadata' || ['denied','quota'].includes(error.code))throw error;
      result={...await rest(url),via:'REST'};
    }
    cache.set(key,result);return result;
  }
  return {read,async close(){
    const active=session;session=undefined;
    if(active)await (await active.catch(()=>null))?.close();
  }};
}

// Return only a limited sanitized excerpt, or a single image. Never expose
// a caller-chosen URL, file key, MCP method or identity to the model.
export function designResult(result,offset=0){
  if(result.image)return {content:[result.image]};
  const text=result.text.split('\n').map(clean).join('\n');
  return {text:text.slice(offset,offset+6000),next:offset+6000<text.length?offset+6000:null,revision:result.revision};
}
