// Real runner + real checkout precondition. The fixture has no order creation step.
import { spawn } from 'node:child_process';
import { access,copyFile,mkdir,mkdtemp,readFile,writeFile } from 'node:fs/promises';
import { resolve,join } from 'node:path';
import { pathToFileURL } from 'node:url';
import assert from 'node:assert/strict';

await access('.ios-smoke-tools/one-click.lock').then(()=>{throw Error('已有运行器会话');},e=>{if(e.code!=='ENOENT')throw e;});
const base=resolve('学什么测试用例仓库');
const url=file=>JSON.stringify(pathToFileURL(join(base,file)).href);
await mkdir('reports',{recursive:true});
const repo=await mkdtemp(resolve('reports/milestone-one-'));
console.log('里程碑一真机验收',repo);
await writeFile(join(repo,'app.mjs'),`export {createApp} from ${url('app.mjs')};`);
await writeFile(join(repo,'suites.mjs'),`import {suites as original,startupCase} from ${url('suites.mjs')};
export {startupCase};
const parent=original.find(s=>s.id==='parent-payment');
export const suites=[{...parent,title:'家长缴费 · 下单前导航验收',cases:[{
  ...parent.cases[0],title:'只验证待付款空态、已有导航和首页恢复',
  async run(app){
    const rows=await app.pendingPayment.snapshot();
    if(rows.length)throw Error('该账号存在待付款订单，空态前提不满足');
  }
}]}];`);
const dir='cases/learned/ios';
const branch=join(dir,'branch-107fb50e3c7ea538fe3d4b1a.json');
await mkdir(join(repo,dir),{recursive:true});
await copyFile(join(base,branch),join(repo,branch));
const report=join(repo,'ios-smoke.xml');
const env={...process.env,IOS_TEST_SUITE:'parent-payment',IOS_TEST_CASE_REPO:repo,IOS_SMOKE_REPORT_PATH:report,
  IOS_AGENT_PROVIDER:'sdk',IOS_CODEX_MODE:'auto',IOS_TRACE_OFFLINE:'1'};
const proc=spawn(process.execPath,['ios-ipa-smoke.mjs','--installed'],{env,stdio:'inherit'});
assert.equal(await new Promise((res,rej)=>proc.on('error',rej).on('close',res)),0);
const xml=(await readFile(report,'utf8')).replaceAll('&quot;','"');
assert.match(xml,/下单前 · 记录待付款订单/);
assert.match(xml,/下单前已记录 0 笔可见待付款订单/);
assert.match(xml,/返回学什么首页/);
assert.match(xml,/"replays":1/);
assert.match(xml,/"goal":"branch"/);
assert.match(xml,/"status":"verified"/);
assert.doesNotMatch(xml,/"(?:calls|tokens)":[1-9]/);
