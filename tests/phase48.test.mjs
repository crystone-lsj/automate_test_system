import test from 'node:test';
import assert from 'node:assert/strict';
import {execFile} from 'node:child_process';
import {promisify} from 'node:util';
import {mkdtemp,readFile,writeFile,rm} from 'node:fs/promises';
import {tmpdir} from 'node:os';
import {join} from 'node:path';
const exec=promisify(execFile);
async function workspace(t){const dir=await mkdtemp(join(tmpdir(),'phase48-'));t.after(()=>rm(dir,{recursive:true,force:true}));return dir;}
test('AT-01/03/04/05/11/20 production runner loads parent page, learns with mock model then replays offline', async t=>{
  const dir=await workspace(t);
  const base=new URL('../学什么测试用例仓库/',import.meta.url);
  await writeFile(join(dir,'app.mjs'),`export {createApp} from '${base}app.mjs'`);
  await writeFile(join(dir,'suites.mjs'),`import parent from '${base}cases/parent-payment.mjs';
    export const startupCase={id:'startup',title:'模拟登录',run:async()=>{}};
    export const suites=[{...parent,cases:[{...parent.cases.find(c=>c.id==='cart-from-home'),account:undefined,prepare:undefined,title:'模拟选课导航',
      async run(app){const rows=await app.pendingPayment.snapshot();if(rows.length)throw Error('baseline');}}]}];`);
  for(const offline of ['0','1']){
    const report=join(dir,offline+'.xml'),html=join(dir,offline+'.html');
    const {stdout}=await exec(process.execPath,['--import','./tests/phase48/mock-host.mjs','ios-ipa-smoke.mjs','--installed'],{
      env:{PATH:process.env.PATH,HOME:dir,IOS_CODEX_MODE:'recovery',IOS_AGENT_PROACTIVE:'1',IOS_TEST_SUITE:'parent-payment',IOS_TEST_CASE_REPO:dir,IOS_SMOKE_REPORT_PATH:report,IOS_TRACE_OFFLINE:offline},timeout:20000});
    assert.match(stdout,/下单前 · 记录待付款订单/);assert.match(stdout,/已记录 0 笔/);
    assert.match(stdout,/MOCK_BACK_TO_TABS/);
    const xml=(await readFile(report,'utf8')).replaceAll('&quot;','"');
    assert.match(xml,/kind="business" code="cart-from-home"/);
    assert.match(xml,offline==='0'?/"inputTokens":10/:/"replays":1/);
    await exec('python3',['ios-report.py',report,html,'模拟设备 + 模拟模型','0']);
    const text=await readFile(html,'utf8');
    assert.match(text,/业务用例<b>1/);assert.match(text,/前置 1/);
    assert.match(text,offline==='0'?/输入 10 · 输出 3/:/本地回放 1/);
    if(offline==='0'){assert.match(text,/安全拦截记录 · 1/);assert.match(text,/自动学习成果 · 1/);}
  }
});
test('report separates exploration and original failures, escapes UI text and does not sum cumulative budgets',async t=>{
  const dir=await workspace(t),report=join(dir,'check.xml'),html=join(dir,'check.html');
  const proof=JSON.stringify({codex:{recovery:{calls:1,tokens:7,agent:{budget:{avoided:3,limit:200000}}}}});
  await writeFile(report,`<testsuite tests="2" failures="1"><testcase name="&lt;script&gt;" kind="business" category="business"><failure message="bad"/><system-out>${proof}</system-out></testcase><testcase name="nav" kind="exploration"><system-out>${proof}</system-out></testcase></testsuite>`);
  await exec('python3',['ios-report.py',report,html,'mock','1']);
  const text=await readFile(html,'utf8');
  assert.match(text,/业务通过率<b>0.0%/);assert.match(text,/业务断言 1/);assert.match(text,/避免重复联网 3 次/);
  assert.match(text,/未拆分 14/);assert.doesNotMatch(text,/<script>/);assert.match(text,/&lt;script&gt;/);
});
