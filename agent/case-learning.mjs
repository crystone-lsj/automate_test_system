import { mkdir, readFile, readdir, rename, rm, writeFile } from 'node:fs/promises';
import { randomUUID } from 'node:crypto';
import { join } from 'node:path';
import { digest } from './device.mjs';

const hash = v => typeof v==='string' && /^[0-9a-f]{24}$/.test(v);
const id = v => typeof v==='string' && /^[a-zA-Z0-9_-]{1,80}$/.test(v);
const directory='cases/learned/ios';
const literal=v=>typeof v==='string' && /^[\p{Script=Han}a-zA-Z -]{2,36}$/u.test(v);
export const validSteps=steps=>Array.isArray(steps) && steps.length>0 && steps.length<=12 && steps.every((s,i)=>
  s && hash(s.before) && hash(s.after) && s.before!==s.after && ['native','web'].includes(s.surface) &&
  (!i || (steps[i-1].after===s.before && (steps[i-1].to??steps[i-1].surface)===s.surface)) &&
  (s.action==='switch_context' && hash(s.target) && ['native','web'].includes(s.to) || s.action==='click_element' && hash(s.target) || s.action==='scroll_page' && ['up','down'].includes(s.direction) || s.action==='go_back'));
const keyFor=({kind,suite,source,anchor,steps,expect})=>digest([kind,suite,kind==='patch'?source:null,anchor,steps,expect]);
const statuses=new Set(['CANDIDATE','NAVIGATION_VERIFIED','VERIFIED','ACTIVE','INVALID']);
function valid(d) {
  return d?.version===1 && (d.status===undefined || statuses.has(d.status)) && ['patch','branch'].includes(d.kind) && id(d.source) && id(d.suite) && hash(d.anchor) &&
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

// Navigation proof and business proof are deliberately different transitions.
export async function markLearned(repo,entry,status) {
  if(!valid(entry) || !statuses.has(status))throw Error('学习路径或状态无效');
  const current=entry.status??'CANDIDATE';
  if(current===status || status==='NAVIGATION_VERIFIED' && ['VERIFIED','ACTIVE'].includes(current))return;
  const next={CANDIDATE:['NAVIGATION_VERIFIED','INVALID'],NAVIGATION_VERIFIED:['VERIFIED','INVALID'],
    VERIFIED:['ACTIVE','INVALID'],ACTIVE:['INVALID'],INVALID:['CANDIDATE']};
  if(!next[current].includes(status))throw Error('学习路径缺少前序验证');
  const file=join(repo,directory,`${entry.kind}-${entry.key}.json`);
  const disk=JSON.parse(await readFile(file,'utf8'));
  if(!valid(disk)||disk.key!==entry.key||disk.status!==entry.status)throw Error('学习文件已变化，请重新加载');
  const history=[...(disk.history??[]).slice(-7),{status,at:new Date().toISOString()}];
  const tmp=`${file}.${randomUUID()}.tmp`;
  try {
    await writeFile(tmp,JSON.stringify({...disk,status,history},null,2)+'\n',{flag:'wx',mode:0o600});
    await rename(tmp,file);Object.assign(entry,{status,history});
  } finally {await rm(tmp,{force:true}).catch(()=>{});}
}

export function caseLearning({repo,suite,source,entries=[],titles=[],notice=console.log}) {
  if(!id(suite) || !id(source))throw Error('学习范围无效');
  const terms=requirementTerms(titles);
  const changes=[];
  const patches=anchor=>entries.filter(e=>e.kind==='patch' && e.status!=='INVALID' && e.suite===suite && e.source===source && e.anchor===anchor);
  async function save(kind,anchor,steps,expect) {
    if(!validSteps(steps))return;
    const status=kind==='branch'?'CANDIDATE':'NAVIGATION_VERIFIED';
    const data={version:1,kind,suite,source,anchor,steps,expect,status,origin:'runtime',history:[{status,at:new Date().toISOString()}]};
    data.key=keyFor(data);
    if(!valid(data))return;
    const prior=entries.find(e=>e.key===data.key);
    if(prior){
      if(prior.status==='INVALID'){
        await markLearned(repo,prior,'CANDIDATE');
        if(kind==='patch')await markLearned(repo,prior,'NAVIGATION_VERIFIED');
      }
      return prior;
    }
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
    mark:async(entry,status)=>{
      try {await markLearned(repo,entry,status);}
      catch {notice('[自动学习] 状态写入失败，保留原文件');}
    },
    patch:(anchor,steps)=>save('patch',anchor,steps,{type:'predicate'}),
    branch:(anchor,steps,expect)=>save('branch',anchor,steps,expect)};
}

// Reuse the original, trusted navigation prefix. The runner stops at the new
// assertion and never executes the remainder of the parent case.
export function derivedCases(suite,entries) {
  return entries.filter(e=>e.kind==='branch' && e.suite===suite.id && valid(e)).flatMap(entry=>{
    const source=suite.cases.find(c=>c.id===entry.source);
    if(!source)return [];
    if(entry.status==='INVALID')return [];
    const navigation={id:`learned-${entry.key}`,title:`独立分支 · ${entry.expect.topic}（来源 ${source.id}）`,account:source.account,
      prepare:source.prepare,learned:entry,source,run:source.run};
    const continuation=entry.expect.type==='destination' && suite.continuations?.[entry.expect.topic];
    if(typeof continuation!=='function' || !['NAVIGATION_VERIFIED','VERIFIED','ACTIVE'].includes(entry.status))return [navigation];
    return [navigation,{...navigation,id:`full-${entry.key}`,title:`${entry.expect.topic} · 完整回归（来源 ${source.id}）`,continuation}];
  });
}

// The caller supplies the continuation from the trusted suite registry. A
// learned JSON file can never supply executable code or relax an assertion.
export async function validateContinuation(repo,testCase,app,input,baseline) {
  const {learned,continuation}=testCase;
  if(!valid(learned) || !['NAVIGATION_VERIFIED','VERIFIED','ACTIVE'].includes(learned.status) || typeof continuation!=='function')
    throw Error('请先验证独立导航');
  await continuation(app,input,baseline);
  if(learned.status==='ACTIVE')return;
  await markLearned(repo,learned,'VERIFIED');
  await markLearned(repo,learned,'ACTIVE');
  console.log('[自动学习] 完整回归通过，下一轮加入套件');
}
