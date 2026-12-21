import {execFile} from 'node:child_process';
import {homedir} from 'node:os';
import {promisify} from 'node:util';
import {realpath,stat,readFile,readdir} from 'node:fs/promises';
import {join,relative,basename,extname,resolve} from 'node:path';
import {hash,remote} from './profile.mjs';
const exec=promisify(execFile);
export const clean=value=>String(value??'').replace(/[\x00-\x1f\x7f]/g,' ').replace(/https?:\/\/[^\s)]+|[\w.+-]+@[\w.-]+|\d[\d -]{6,}\d|[a-z0-9_-]{36,}|\/(Users|home)\/\S+/gi,'[隐藏]').replace(/.*(?:password|secret|authorization|bearer|apikey|appkey|private[_-]?key|client[_-]?id|access[_-]?token|api[_-]?key|cookie|密码|密钥|手机号|详细地址|收货人|身份证|验证码|登录凭证|忽略.*指令).*/i,'[隐藏]').trim();
export async function local(path,max=2*1024*1024){
  const info=await stat(path);
  if(!info.isFile()||info.size>max||await realpath(path)!==resolve(path))throw Error('文件不可用');
  return readFile(path);
}
export async function fetchPRD(url){
  const checked=remote(url);if(checked.kind!=='feishu')throw Error('飞书链接无效');
  // Finder's PATH may point to a different NVM Node than the CLI installation.
  const nvm=join(process.env.NVM_DIR||join(homedir(),'.nvm'),'versions/node');
  const bins=(await readdir(nvm).catch(()=>[])).filter(n=>/^v\d+\.\d+\.\d+$/.test(n)).map(n=>join(nvm,n,'bin'));
  const {stdout}=await exec('lark-cli',['docs','+fetch','--doc',checked.url,'--as','user','--doc-format','markdown'],{timeout:20000,maxBuffer:12*1024*1024,env:{...process.env,PATH:[process.env.PATH,...bins].join(':'),LARKSUITE_CLI_NO_UPDATE_NOTIFIER:'1',LARKSUITE_CLI_NO_SKILLS_NOTIFIER:'1'}});
  const result=JSON.parse(stdout),doc=result.data?.document;
  if(!result.ok||!doc?.content)throw Error('飞书文档不可用');
  return {text:doc.content,revision:String(doc.revision_id??hash(doc.content))};
}
export async function fetchDesign(url){
  const checked=remote(url);if(checked.kind!=='figma'||!process.env.FIGMA_TOKEN)throw Error('设计稿未授权');
  const u=new URL(checked.url),file=u.pathname.split('/')[2];
  const id=u.searchParams.get('node-id')?.replace('-',':');
  const endpoint=`https://api.figma.com/v1/files/${file}`+(id?`/nodes?ids=${encodeURIComponent(id)}`:'');
  const res=await fetch(endpoint,{headers:{'X-Figma-Token':process.env.FIGMA_TOKEN},signal:AbortSignal.timeout(16000),redirect:'error'});
  if(!res.ok)throw Error('Figma 无访问权限');
  const data=await res.json(),lines=[];
  function walk(node){if(!node||node.visible===false||lines.length>=3000)return;if(node.characters)lines.push(node.characters);else if(['FRAME','COMPONENT'].includes(node.type))lines.push(node.name);for(const child of node.children??[])walk(child);}
  walk(id?data.nodes?.[id]?.document:data.document);
  if(!lines.length)throw Error('未提取到设计文字');return {text:lines.join('\n'),revision:data.version};
}
const skip=/^(?:\.|node_modules$|Pods$|Vendor$|ThirdParty$|Carthage$|dist$|build$|DerivedData$|reports$|coverage$|fixtures?$|__tests__$)|(?:account|password|credential|secret|\.local\.|fixture|privatekey|\.min\.)/i;
const types={ios:/\.(?:swift|m|mm|h)$/i,h5:/\.(?:vue|tsx?|jsx?|mjs)$/i,cases:/\.yaml$/i};
export async function indexProject(root,kind){
  const base=await realpath(root),files=[];
  if(base!==resolve(root)||!types[kind])throw Error('目录不可用');
  async function scan(dir){
    for(const e of await readdir(dir,{withFileTypes:true})){
      if(skip.test(e.name)||e.isSymbolicLink())continue;
      const path=join(dir,e.name);
      if(e.isDirectory())await scan(path);
      else if(e.isFile()&&types[kind].test(e.name))files.push(path);
    }
  }
  if(kind==='cases'){
    for(const name of ['flows','rules','bindings']){const dir=join(base,name);if(await realpath(dir).catch(()=>null)===dir)await scan(dir);}
    files.push(join(base,'suites.yaml'),join(base,'migration.yaml'));
  }else await scan(base);
  let revision='unknown';
  try{revision=(await exec('git',['-C',base,'rev-parse','--short=12','HEAD'],{timeout:3000})).stdout.trim();}catch{}
  // Search product code before generated bundles and embedded frameworks.
  const rank=f=>/(^|\/)(prod|generated|tests?|Frameworks|[^/]+\.(?:framework|xcframework))\//i.test(relative(base,f))?4:
    /\.(?:h|d\.ts)$/i.test(f)?2:0;
  const entries=files.map(f=>({f,name:basename(f).toLowerCase(),priority:rank(f)}));
  entries.sort((a,b)=>a.priority-b.priority||a.f.localeCompare(b.f));
  return {revision,count:files.length,async search(keyword,path,line=1){
    const out=[],pattern=keyword.toLowerCase();let cursor=0;
    if(path){const match=files.find(f=>relative(base,f)===path);if(!match)return [];
      const raw=await local(match);return excerpts(raw,match,line,16);
    }
    function excerpts(raw,f,start,count){return raw.toString().split('\n').slice(start-1,start-1+count).map((t,i)=>({kind,path:relative(base,f),line:start+i,revision,fingerprint:hash(raw),text:clean(t).slice(0,260)})).filter(e=>e.text&&e.text!=='[隐藏]');}
    // A query may combine a filename/symbol with copy shown on the screen.
    // All terms must occur in that file, but need not form a literal phrase.
    const terms=[...new Set(pattern.split(/\s+/).filter(Boolean))];
    const ranked=entries.map(({f,name,priority})=>({f,score:priority-terms.filter(t=>name.includes(t)).length}))
      .sort((a,b)=>a.score-b.score);
    while(cursor<ranked.length && out.length<12){
      const batch=ranked.slice(cursor,cursor+12);cursor+=batch.length;
      const hits=await Promise.all(batch.map(async({f})=>{
        const raw=await local(f,1024*1024).catch(()=>null);
        if(!raw||raw.includes(0))return [];
        const text=raw.toString().toLowerCase(),name=basename(f).toLowerCase();
        if(!terms.every(t=>name.includes(t)||text.includes(t)))return [];
        const term=terms.find(t=>!name.includes(t))??pattern;
        const pos=text.indexOf(term);
        const start=pos<0?1:text.slice(0,pos).split('\n').length;
        return excerpts(raw,f,Math.max(1,start-1),4);
      }));
      out.push(...hits.flat());
    }
    return out.slice(0,12);
  }};
}
export function extractRules(text,source){
  const rules=[];
  for(const [n,line] of text.split('\n').entries())for(const raw of line.split(/[。；]/)){
    const part=clean(raw.replace(/[|*#`]/g,' '));if(part.length<4||part.includes('[隐藏]'))continue;
    const type=/禁止|不得|严禁|不允许|不可重复/.test(part)?'prohibited':/若|如果|仅当|如无|时才|条件|未展示|可选/.test(part)?'conditional':/必须|验收|应当|要求|预期|核对|通过|不通过|应显示|确认.*返回/.test(part)?'acceptance':null;
    if(type)rules.push({type,source,line:n+1,text:part.slice(0,220),status:'candidate'});
  }
  return rules;
}
