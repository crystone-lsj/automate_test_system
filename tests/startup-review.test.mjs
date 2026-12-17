import test from 'node:test';
import assert from 'node:assert/strict';
import {reviewLogin} from '../agent/startup-review.mjs';
import {suiteAgent} from '../agent/suite-agent.mjs';
import {aiScheduler} from '../agent/ai-scheduler.mjs';
import {passwordLogin,loginState} from '../学什么测试用例仓库/pages/password-login.mjs';
const phone='12345678901',password='fake-secure';
const form=(account='',secret='',enabled=true)=>`<XCUIElementTypeTextField visible="true" value="${account}"/><XCUIElementTypeSecureTextField visible="true" value="${secret}"/><XCUIElementTypeButton visible="true" label="登录" enabled="${enabled}"/>`;
const masked='•'.repeat(password.length);
function fixture(mode){
  const calls=[],turns=[],pages=[];
  const agent=suiteAgent({suite:{id:'test'},scheduler:aiScheduler(),log(){},connect:async()=>({async decide({summary}){
    turns.push(summary);return {action:summary.actions[0],tokens:1};}})});
  let account='',secret='',clock=0,n=0;
  const options={phone,password,tree:form(),now:()=>clock,note(){},beginPage:(name,p)=>pages.push(p),setStage(){},authorize:agent.startup,
    find:async()=> 'login',request:async(method,path,body,ms)=>{
      calls.push(path);
      if(path==='/elements')return [{'element-6066-11e4-a52e-4f735466cecf':body.value.includes('Secure')?'secret':'account'}];
      if(path==='/source')return form(account,secret);
      if(path==='/element/account/value'){assert.equal(ms,30000);account=body.text;return;}
      if(path==='/element/secret/value'){
        assert.equal(ms,45000);assert.equal(body.text,password);
        if(mode==='ok'){secret=masked;return;}
        throw new DOMException('timed out','TimeoutError');
      }
      assert.equal(path,'/element/login/click');
    },review:async(parse,applied)=>reviewLogin({parse,applied,bundleId:'test',clock:()=>clock,sleep:async ms=>{clock+=ms;},read:async route=>{
      if(route==='/context')return mode==='wrong-view'?'WEBVIEW':'NATIVE_APP';
      if(route==='/execute/sync')return {bundleId:mode==='other-app'?'other':'test'};
      if(mode==='late' && ++n===2)secret=masked;
      return form(account,secret);
    }})};
  return {calls,turns,pages,async run(){await agent.begin({id:'test'},{startup:true});await passwordLogin(options);}};
}
test('normal login uses one initial decision, skips empty clear and redundant focus',async()=>{
  const f=fixture('ok');await f.run();assert.equal(f.turns.length,1);
  assert.deepEqual(f.calls.filter(s=>s.startsWith('/element/')),['/element/account/value','/element/secret/value','/element/login/click']);
  assert.deepEqual(f.pages.map(p=>p.timeout),[120000,90000]);
});
test('late secure input resumes through Agent using only boolean state and clicks login once',async()=>{
  const f=fixture('late');await f.run();assert.equal(f.turns.length,2);
  assert.equal(f.turns[1].actions[0],'script:resume-password');
  assert.doesNotMatch(JSON.stringify(f.turns),/12345678901|fake-secure|•|XCUI/);
  assert.equal(f.calls.filter(s=>s.endsWith('secret/value')).length,1);
  assert.equal(f.calls.filter(s=>s.endsWith('login/click')).length,1);
});
for(const reason of ['unknown','other-app','wrong-view'])test(`no login or repeated input on ${reason}`,async()=>{
  const f=fixture(reason);await assert.rejects(f.run(),{name:'TimeoutError'});
  assert.equal(f.calls.filter(s=>s.endsWith('secret/value')).length,1);assert.ok(!f.calls.some(s=>s.endsWith('login/click')));
});
test('login button alone, placeholder, partial password and account mismatch are insufficient',()=>{
  assert.ok(!loginState(form(phone,'请输入密码'),phone,password).passwordReady);
  assert.ok(!loginState(form(phone,'•••'),phone,password).passwordReady);
  assert.ok(!loginState(form('other',masked),phone,password).phoneMatches);
  assert.ok(!loginState(form(phone,masked,false),phone,password).enabled);
  assert.ok(!loginState(form()+form(),phone,password).form);
});
