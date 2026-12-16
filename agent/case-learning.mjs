import { mkdir, readFile, readdir, rename, rm, writeFile } from 'node:fs/promises';
import { randomUUID } from 'node:crypto';
import { join } from 'node:path';
import { digest } from './device.mjs';

const hash = v => typeof v==='string' && /^[0-9a-f]{24}$/.test(v);
const id = v => typeof v==='string' && /^[a-zA-Z0-9_-]{1,80}$/.test(v);
const directory='cases/learned/ios';
const literal=v=>typeof v==='string' && /^[\p{Script=Han}a-zA-Z -]{2,36}$/u.test(v);
const validSteps=steps=>Array.isArray(steps) && steps.length>0 && steps.length<=12 && steps.every((s,i)=>
  s && hash(s.before) && hash(s.after) && s.before!==s.after && ['native','web'].includes(s.surface) &&
  (!i || (steps[i-1].after===s.before && (steps[i-1].to??steps[i-1].surface)===s.surface)) &&
  (s.action==='switch_context' && hash(s.target) && ['native','web'].includes(s.to) || s.action==='click_element' && hash(s.target) || s.action==='scroll_page' && ['up','down'].includes(s.direction) || s.action==='go_back'));
const keyFor=({kind,suite,source,anchor,steps,expect})=>digest([kind,suite,kind==='patch'?source:null,anchor,steps,expect]);
function valid(d) {
  return d?.version===1 && ['patch','branch'].includes(d.kind) && id(d.source) && id(d.suite) && hash(d.anchor) &&
    validSteps(d.steps) && ['predicate','destination','marker'].includes(d.expect?.type) &&
    (d.kind==='patch'?d.expect.type==='predicate':d.expect.type!=='predicate' && literal(d.expect.topic) &&
      (d.expect.type==='destination'?hash(d.expect.destination):hash(d.expect.marker))) && d.key===keyFor(d);
}

// Only words from trusted test metadata are eligible for persistence. UI strings,
// inputs, handles, URLs, and model-generated code are never written to case files.
export function requirementTerms(titles=[]) {
  const terms=new Set();
  for(const title of titles)for(const word of String(title).match(/[\p{Script=Han}]{2,}|[a-zA-Z]{3,}/gu)??[]) {
    if (literal(word))terms.add(word);
    if (/^[\p{Script=Han}]+$/u.test(word))for(let i=0;i<word.length-1;i++) {
      const pair=word.slice(i,i+2);
      if(!/^(查看|打开|进入|选择|列表|页面|首页|回归|测试|确认|入口|返回|核对|切换|点击|默认|验证|成功|全部|详情|我的|其他|新增|结果|流程|管理|操作)$/.test(pair))terms.add(pair);
    }
  }
  return [...terms].filter(literal).sort((a,b)=>b.length-a.length).slice(0,160);
}

export async function readLearned(repo,notice=console.warn) {
  const dir=join(repo,directory);
  let files;
  try {files=await readdir(dir,{withFileTypes:true});} catch(error) {if(error.code!=='ENOENT')notice('无法读取自动学习用例');return [];}
  const entries=[];
  for(const file of files.sort((a,b)=>a.name.localeCompare(b.name))) {
    if(!file.isFile() || !/^(patch|branch)-[a-f0-9]{24}\.json$/.test(file.name))continue;
    try {
      const raw=await readFile(join(dir,file.name),'utf8');
      if(raw.length>32768)throw Error();
      const data=JSON.parse(raw);
      if(!valid(data) || file.name!==`${data.kind}-${data.key}.json`)throw Error();
      entries.push(data);
    } catch {notice(`跳过无效学习文件 ${file.name}`);}
  }
  return entries;
}

export function caseLearning({repo,suite,source,entries=[],titles=[],notice=console.log}) {
  if(!id(suite) || !id(source))throw Error('学习范围无效');
  const terms=requirementTerms(titles);
  const changes=[];
  const patches=anchor=>entries.filter(e=>e.kind==='patch' && e.suite===suite && e.source===source && e.anchor===anchor);
  async function save(kind,anchor,steps,expect) {
    if(!validSteps(steps))return;
    const data={version:1,kind,suite,source,anchor,steps,expect};
    data.key=keyFor(data);
    if(!valid(data) || entries.some(e=>e.key===data.key))return;
    const path=join(directory,`${kind}-${data.key}.json`);
    const tmp=join(repo,`${path}.${randomUUID()}.tmp`);
    try {
      await mkdir(join(repo,directory),{recursive:true});
      await writeFile(tmp,JSON.stringify(data,null,2)+'\n',{flag:'wx',mode:0o600});
      await rename(tmp,join(repo,path));
      entries.push(data);
      const caseId=kind==='branch'?`learned-${data.key}`:source;
      changes.push({kind,caseId,path,steps:steps.length,topic:expect.topic});
      notice(`[自动学习] ${kind==='branch'?'新增分支用例':'补充原用例'} ${caseId} · ${path}`);
    } catch {notice('[自动学习] 写入用例失败，保留原执行结果');}
    finally {await rm(tmp,{force:true}).catch(()=>{});}
  }
  return {terms,patches,changes,
    patch:(anchor,steps)=>save('patch',anchor,steps,{type:'predicate'}),
    branch:(anchor,steps,expect)=>save('branch',anchor,steps,expect)};
}

// Reuse the original, trusted navigation prefix. The runner stops at the new
// assertion and never executes the remainder of the parent case.
export function derivedCases(suite,entries) {
  return entries.filter(e=>e.kind==='branch' && e.suite===suite.id && valid(e)).flatMap(entry=>{
    const source=suite.cases.find(c=>c.id===entry.source);
    if(!source)return [];
    return [{id:`learned-${entry.key}`,title:`独立分支 · ${entry.expect.topic}（来源 ${source.id}）`,account:source.account,
      prepare:source.prepare,learned:entry,source,run:source.run}];
  });
}
