// Run the production sample route, fenced before any add/diagnosis or checkout.
import {mkdir,mkdtemp,writeFile,rmdir,readFile} from 'node:fs/promises';
import {resolve,join} from 'node:path';
import {spawn} from 'node:child_process';
import {once} from 'node:events';
import assert from 'node:assert/strict';
const base=new URL('../../学什么测试用例仓库/',import.meta.url);
await mkdir('reports',{recursive:true});
const dir=await mkdtemp(resolve('reports/course-stability-'));
const lock=resolve('.ios-smoke-tools/one-click.lock');
console.log(dir);
await writeFile(join(dir,'app.mjs'),`import {createCourseSelection} from '${base}pages/course-selection.mjs';
export function createApp(opts){
  let detail=false,verified=false;
  const request=Object.assign(async(method,path,...args)=>{
    if(detail && method!=='GET' && path!=='/context')throw Error('详情页仅允许读取');
    return opts.request(method,path,...args);
  },opts.request);
  const query=request.read;
  request.read=async(...args)=>{
    const value=await query(...args);
    if(detail && value?.name)console.log('详情标题',value.name);
    if(Array.isArray(value)&&value[0]?.name)console.log('列表标题',value[0].name);
    return value;
  };
  const done=Error('checked');
  const course=createCourseSelection({...opts,request,
    beginPage(title,options){if(title==='班级详情')detail=true;opts.beginPage(title,options);},
    setStage(title){if(detail && ['点击「诊断后添加」','点击添加选课单并核对购物车角标'].includes(title)){verified=true;throw done;}opts.setStage(title);}});
  return {async prepareForBusinessTests(){},async inspect(){
    await course.openSampleList();
    try{await course.addCourseFromList();}catch(error){if(error!==done)throw error;}
    if(!verified)throw Error('详情页尚未就绪或未找到加购入口');
  }};
}`);
await writeFile(join(dir,'suites.mjs'),`export const suites=[{id:'parent-payment',title:'课程详情稳定性专项',cases:[{id:'sample-detail',title:'首页抽测第一门课程，仅核对详情',run:app=>app.inspect()}]}];`);
await mkdir(lock);
try{
  const file=join(dir,'ios-smoke.xml');
  const child=spawn(process.execPath,['ios-ipa-smoke.mjs','--installed'],{stdio:'inherit',env:{...process.env,IOS_TEST_SUITE:'parent-payment',IOS_CODEX_MODE:'script',IOS_TEST_CASE_REPO:dir,IOS_SMOKE_REPORT_PATH:file}});
  const [code]=await once(child,'exit');
  const report=spawn('python3',['ios-report.py',file,join(dir,'index.html'),'真实 iPad · 只读详情',String(code)],{stdio:'inherit'});
  await once(report,'exit');
  const xml=await readFile(file,'utf8');assert.match(xml,/stability/);process.exitCode=code??1;
}finally{await rmdir(lock);}
