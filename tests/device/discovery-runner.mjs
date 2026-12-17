// The production runner, real page objects, isolated learning directory. No checkout code.
import { spawn } from 'node:child_process';
import { mkdir,mkdtemp,writeFile,readFile,access } from 'node:fs/promises';
import { resolve,join } from 'node:path';
import { pathToFileURL } from 'node:url';
import assert from 'node:assert/strict';
import { readLearned } from '../../agent/case-learning.mjs';
const base=resolve('学什么测试用例仓库');
const moduleUrl=file=>JSON.stringify(pathToFileURL(join(base,file)).href);
await mkdir('reports',{recursive:true});
const repo=await mkdtemp(resolve('reports/discovery-runner-'));
console.log('隔离真机验收',repo);
await writeFile(join(repo,'app.mjs'),`export {createApp} from ${moduleUrl('app.mjs')};`);
await writeFile(join(repo,'suites.mjs'),`import {suites as original,startupCase} from ${moduleUrl('suites.mjs')};
export {startupCase};
const parent=original.find(s=>s.id==='parent-payment');
export const suites=[{...parent,continuations:{},cases:[{...parent.cases[0],title:'选课入口探索与复核（仅导航）',async run(app){
  const baseline=await app.pendingPayment.snapshot();
  if(baseline.length)throw Object.assign(Error('当前账号已有待付款订单，不执行空态专项'),{code:'IOS_OPTIONAL_ABSENT'});
}}]}];`);
const docs='requirements/parent-payment';
await mkdir(join(repo,docs),{recursive:true});
await writeFile(join(repo,docs,'test-plan.md'),await readFile(join(base,docs,'test-plan.md')));
for(const mode of ['online','offline']) {
  await access('.ios-smoke-tools/one-click.lock').then(()=>{throw Error('已有运行器会话');},e=>{if(e.code!=='ENOENT')throw e;});
  const report=join(repo,mode+'.xml');
  const env={...process.env,IOS_TEST_SUITE:'parent-payment',IOS_TEST_CASE_REPO:repo,IOS_SMOKE_REPORT_PATH:report,
    IOS_CODEX_MODE:'recovery',IOS_AGENT_PROACTIVE:'1',IOS_AGENT_PROVIDER:'sdk',IOS_TRACE_OFFLINE:mode==='offline'?'1':'0'};
  const proc=spawn(process.execPath,['ios-ipa-smoke.mjs','--installed'],{env,stdio:'inherit'});
  assert.equal(await new Promise((res,rej)=>proc.on('error',rej).on('close',res)),0);
  const xml=(await readFile(report,'utf8')).replaceAll('&quot;','"');
  if(xml.includes('当前账号已有待付款订单') && xml.includes('<skipped type="optional"')){
    assert.doesNotMatch(xml,/"(?:calls|tokens)":[1-9]/);
    console.log('SKIP 当前账号已有待付款订单，未执行空态导航，不计为通过');break;
  }
  assert.match(xml,/"restored":1/);
  assert.match(xml,mode==='offline'?/"replays":1/:/"provider":"sdk","attempts":1/);
  if(mode==='offline')assert.doesNotMatch(xml,/"calls":[1-9]/);
  const entries=(await readLearned(repo)).filter(e=>e.kind==='branch');
  assert.equal(entries.length,1);
  assert.equal(entries[0].status,mode==='online'?'CANDIDATE':'NAVIGATION_VERIFIED');
}
