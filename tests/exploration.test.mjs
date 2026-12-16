import test from 'node:test';
import assert from 'node:assert/strict';
import {mkdtemp,rm,readFile} from 'node:fs/promises';
import {tmpdir} from 'node:os';
import {join} from 'node:path';
import {caseLearning,derivedCases,readLearned,markLearned,validateContinuation} from '../agent/case-learning.mjs';
import {knowledgeStore} from '../agent/knowledge-store.mjs';
import {discoverEntries,suiteGoals} from '../agent/exploration.mjs';
import {digest} from '../agent/device.mjs';
import payment from '../学什么测试用例仓库/cases/parent-payment.mjs';
const step={surface:'native',action:'click_element',before:digest('home'),target:digest('control'),after:digest('destination')};
async function temp(t){const repo=await mkdtemp(join(tmpdir(),'ios-explore-'));t.after(()=>rm(repo,{recursive:true,force:true}));return repo;}
test('4.5 derive reversible entries from goal and visible controls on both surfaces',async()=>{
  const controls=['查看借阅','购买课程','查看历史','去提交作业','前往登录','查看借阅记录','查看借阅记录'];
  for(const surface of ['web','native']){
    const elements=controls.map(label=>({label,clickable:true,role:surface==='web'?'button':'Button'}));
    const list=discoverEntries({surface,elements,terms:['借阅'],pageId:'library'});
    assert.deepEqual(list.map(e=>e.button),['查看借阅']);
    assert.equal(discoverEntries({elements:[...elements,{dialog:true}],terms:['借阅']}).length,0);
  }
  const context=await suiteGoals('学什么测试用例仓库','parent-payment',['选课','账号12345678']);
  assert.ok(context.requirements.length);assert.doesNotMatch(JSON.stringify(context),/12345678|https?:/);
});
test('4.6 one candidate, independent navigation, trusted continuation and activation only after validation',async t=>{
  const repo=await temp(t),entries=[];
  const learning=caseLearning({repo,entries,suite:payment.id,source:'cart-from-home'});
  const save=()=>learning.branch(digest('anchor'),[step],{type:'destination',topic:'课程列表',destination:digest(['destination','课程列表'])});
  await save();await save();assert.equal(entries.length,1);
  const entry=entries[0];assert.equal(entry.status,'CANDIDATE');
  assert.equal(derivedCases(payment,entries).length,1);
  await assert.rejects(markLearned(repo,entry,'ACTIVE'));
  await markLearned(repo,entry,'NAVIGATION_VERIFIED');
  const [navigation,full]=derivedCases(payment,entries);
  assert.equal(navigation.continuation,undefined);assert.ok(full.id.startsWith('full-'));
  await assert.rejects(full.continuation({}, {}, [{pending:true}]),/空订单/);
  const events=[];
  const phase=name=>async()=>{events.push(name);return ['course'];};
  const app={courseSelection:{waitForList:phase('list'),addCourseFromList:phase('add'),openCartFromDetail:phase('cart'),checkoutCart:phase('checkout')},
    orderConfirmation:{manageAndSelect:phase('select'),withOrder:async(_,run)=>run(),exerciseOptions:phase('options'),launchUnpaid:phase('manual-return')},
    pendingPayment:{verifyNew:async()=>assert.fail('未新增订单')}};
  await assert.rejects(validateContinuation(repo,full,app,{},[]),/未新增订单/);
  assert.equal((await readLearned(repo))[0].status,'NAVIGATION_VERIFIED');
  events.length=0;app.pendingPayment.verifyNew=phase('pending');
  await validateContinuation(repo,full,app,{},[]);
  assert.deepEqual(events,['list','add','cart','select','checkout','options','manual-return','pending']);
  assert.equal((await readLearned(repo))[0].status,'ACTIVE');
  await markLearned(repo,entry,'INVALID');assert.equal(derivedCases(payment,entries).length,0);
  await save();assert.equal(entries[0].status,'CANDIDATE');
});
test('4.7 knowledge is shared across suites only at identical build, account, page and goal',async t=>{
  const repo=await temp(t);const ctx={build:'first',account:'secret-account',expectedState:'orders',suite:'one'};
  const store=knowledgeStore(repo,()=>ctx),key=()=>store.key('anchor','screen','fault');
  const id=key();await store.save(id,'verified',[step]);ctx.suite='second';assert.deepEqual(await store.read(key()),[step]);
  for(const prop of ['build','account','expectedState']){const was=ctx[prop];ctx[prop]='second';assert.equal(await store.read(key()),undefined);ctx[prop]=was;}
  await store.save(id,'invalid',[],'raw failure');assert.equal(await store.read(id),undefined);
  const data=await readFile(join(repo,'regressions/agent/ios/knowledge',id+'.json'),'utf8');
  assert.doesNotMatch(data,/secret-account|raw failure/);assert.ok(JSON.parse(data).controls.includes(step.target));
});

test('4.5 a new entry outside the current path is deferred without touching the running case',async()=>{
  const {runnerRecovery}=await import('../agent/runner-recovery.mjs');
  const recovery=runnerRecovery({id:'browse',suite:'library',config:{mode:'off'},device:{},titles:['借阅记录']});
  const match={route:{anchor:digest('pending'),destination:'借阅',button:'查看借阅'}};
  assert.equal(recovery.choose([match],{}),undefined);
  assert.equal(recovery.choose([match],{resetAfterRead:true}),match);
});
