// Verify only payment-method selection with an existing cart. The fixture has no order creation step.
import { spawn } from 'node:child_process';
import { access,mkdir,mkdtemp,readFile,writeFile } from 'node:fs/promises';
import { resolve,join } from 'node:path';
import { pathToFileURL } from 'node:url';
import assert from 'node:assert/strict';

await access('.ios-smoke-tools/one-click.lock').then(()=>{throw Error('已有运行器会话');},e=>{if(e.code!=='ENOENT')throw e;});
const base=resolve('学什么测试用例仓库');
const url=file=>JSON.stringify(pathToFileURL(join(base,file)).href);
await mkdir('reports',{recursive:true});
const repo=await mkdtemp(resolve('reports/payment-scroll-'));
console.log('支付方式定位真机验收',repo);
await writeFile(join(repo,'app.mjs'),`export {createApp} from ${url('app.mjs')};`);
await writeFile(join(repo,'suites.mjs'),`import {suites as original,startupCase} from ${url('suites.mjs')};
export {startupCase};
const parent=original.find(s=>s.id==='parent-payment');
export const suites=[{...parent,title:'家长缴费 · 支付方式定位验收',cases:[{
  ...parent.cases[0],title:'仅选择本单可用渠道，不发起支付',
  async run(app){
    const course=app.courseSelection, order=app.orderConfirmation;
    await course.openCartFromHome();
    if(await course.cartIsEmpty())throw Error('选课单为空，本次不加购');
    const selected=await order.manageAndSelect(process.env.IOS_SCROLL_COURSE);
    await course.checkoutCart();
    await order.withOrder(selected,()=>order.selectMethods('微信支付'));
  }
}]}];`);
const report=join(repo,'ios-smoke.xml');
const env={...process.env,IOS_TEST_SUITE:'parent-payment',IOS_TEST_CASE_REPO:repo,IOS_SMOKE_REPORT_PATH:report,
  IOS_AGENT_PROVIDER:'sdk',IOS_CODEX_MODE:'auto',IOS_TRACE_OFFLINE:'1'};
const proc=spawn(process.execPath,['ios-ipa-smoke.mjs','--installed'],{env,stdio:'inherit'});
assert.equal(await new Promise((res,rej)=>proc.on('error',rej).on('close',res)),0);
const xml=(await readFile(report,'utf8')).replaceAll('&quot;','"');
assert.match(xml,/选择(微信|支付宝)支付/);
assert.match(xml,/本单可用渠道/);
assert.doesNotMatch(xml,/"(?:calls|tokens)":[1-9]|place-order/);
