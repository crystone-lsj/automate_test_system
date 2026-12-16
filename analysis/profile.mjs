import {realpath,stat,mkdir,readFile,writeFile,rename} from 'node:fs/promises';
import {join,resolve,extname,basename} from 'node:path';
import {homedir} from 'node:os';
import {createHash,randomUUID} from 'node:crypto';
export const hash=x=>createHash('sha256').update(x).digest('hex').slice(0,16);
export function suiteKey(s){if(!/^[\w-]{1,80}$/.test(s)||Object.hasOwn(Object.prototype,s))throw Error('套件编号无效');return s;}
export const profilePath=(tools,repo)=>join(tools,'business',hash(resolve(repo))+'.json');
export async function loadProfile(file){
  try{const p=JSON.parse(await readFile(file,'utf8'));if(p.version!==1||!p.projects||!p.suites)throw Error();return p;}
  catch(e){if(e.code==='ENOENT')return {version:1,projects:{},suites:{}};throw Error('本地业务配置不可读，已停止以避免覆盖');}
}
export async function saveProfile(file,p){
  await mkdir(resolve(file,'..'),{recursive:true,mode:0o700});const temp=file+'.'+randomUUID();
  await writeFile(temp,JSON.stringify(p,null,2)+'\n',{mode:0o600,flag:'wx'});await rename(temp,file);
}
export function cleanInput(s){return s.trim().replace(/^(['"])(.*)\1$/,'$2').replace(/\\([ ()'"&])/g,'$1').replace(/^~\//,homedir()+'/');}
export function remote(value){
  if(/^git@[\w.-]+:[\w./-]+$/.test(value))return {kind:'git',url:value};
  let url;try{url=new URL(value);}catch{throw Error('无法识别链接');}
  if(url.password || url.username && !(url.protocol==='ssh:'&&url.username==='git') || !['https:','ssh:'].includes(url.protocol))throw Error('仅支持无凭据的 HTTPS 和 Git SSH 地址');
  const host=url.hostname,base=url.origin+url.pathname;
  if(/(^|\.)(feishu\.cn|larksuite\.com)$/.test(host) && /^\/(wiki|docx)\/[\w-]+\/?$/.test(url.pathname))return {kind:'feishu',url:base};
  if(url.protocol==='https:' && !url.port && /^(www\.)?figma\.com$/.test(host) && /^\/(design|file|proto)\/[\w-]+(?:\/|$)/.test(url.pathname)){
    const id=url.searchParams.get('node-id');
    if(id!==null&&!/^\d+[:-]\d+$/.test(id))throw Error('Figma 节点编号无效');
    return {kind:'figma',url:base+(id?'?node-id='+id:'')};
  }
  if(url.search||url.hash)throw Error('Git 或其他链接请去除查询参数和凭据');
  return {kind:'git',url:url.href};
}
const patterns={prd:/\.(md|markdown|txt)$/i,design:/\.(png|jpe?g|md|txt)$/i,network:/\.(har|json|jsonl)$/i,logs:/\.(log|txt|jsonl)$/i};
export async function source(type,value){
  const input=cleanInput(value);
  if(/^(\w+:\/\/|git@)/.test(input)){
    const item=remote(input);
    if(type==='prd' && item.kind==='feishu'||type==='design' && item.kind==='figma')return item;
    if(['ios','h5','git'].includes(type)&&item.kind==='git')return {...item,project:type};
    if(['prd','design'].includes(type)&&item.kind==='git'&&item.url.startsWith('https://'))return {kind:'reference',url:item.url};
    throw Error('资料类型与链接不匹配');
  }
  const path=await realpath(resolve(input)).catch(()=>{throw Error('找不到本地路径');});
  const meta=await stat(path);
  if(['ios','h5'].includes(type) && meta.isDirectory() && path!=='/' && path!==homedir())return {kind:type,path};
  if(!meta.isFile()||!patterns[type]?.test(extname(path))||/(\.local\.|credentials|password|secret|^\.)/i.test(basename(path)))throw Error('不支持的路径或文件类型');
  return {kind:type,path};
}
export function bind(profile,suite,item){
  suiteKey(suite);
  if(['ios','h5'].includes(item.kind)){profile.projects[item.kind]=item.path;return;}
  const items=profile.suites[suite]??=[];
  if(!items.some(e=>JSON.stringify(e)===JSON.stringify(item)))items.push(item);
}
export function rankSuites(suites,goal){
  const text=goal.toLowerCase();
  return suites.map(s=>{
    const title=[s.id,s.title,...s.cases.map(c=>c.title)].join(' ').toLowerCase();
    const words=[...new Set([...text.matchAll(/(?=([\u4e00-\u9fff]{2}))/g)].map(m=>m[1]))];
    const score=words.filter(w=>title.includes(w)).length+Number(text.includes(s.id))*30+Number(text.includes(s.title))*20;
    return {id:s.id,title:s.title,score};
  }).sort((a,b)=>b.score-a.score);
}
