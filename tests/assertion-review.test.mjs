import test from 'node:test';
import assert from 'node:assert/strict';
import {assertionDevice,reviewAssertion} from '../agent/assertion-review.mjs';
import {exclusiveDevice} from '../agent/device.mjs';
import {inspectOrders,orderPage} from '../学什么测试用例仓库/pages/order-evidence.mjs';
import {hasNewUnpaid} from '../学什么测试用例仓库/pages/pending-payment.mjs';
const receipt={cents:225000,courses:['美育-基础']};
const labels=['我的订单','待付款','【在线】思维','共1个课程 应付款：¥923.00','立即支付','【面授】美育–基础','共1个课程 应付款：¥2,250.00','立即支付'];
const xml=values=>'<XCUIElementTypeApplication visible="true" x="0" y="0" width="500" height="900"/><XCUIElementTypeTable visible="true" x="0" y="0" width="500" height="900"/>'+values.map((label,i)=>`<XCUIElementType${label==='立即支付'?'Button':'StaticText'} visible="true" label="${label}" x="30" y="${50*i}" width="80" height="40"/>`).reverse().join('');
const tree=xml(labels),lines=labels.map((label,y)=>({label,y,confidence:label.includes('¥')?.5:1}));
const assess=extras=>inspectOrders({tree,lines,receipt,previous:[{labels:['思维'],cents:92300}],...extras});
test('geometry and low-confidence monetary OCR require agreement and the original predicate',()=>{
  const r=assess();assert.ok(r.proof);assert.equal(r.summary.native[1].courses[0],'badge');
  assert.ok(hasNewUnpaid(r.baseline,r.cards,receipt));
  assert.ok(!assess({previous:[{labels:['【面授】美育-基础'],cents:225000}]}).proof);
  assert.ok(!assess({lines:[]}).proof);assert.ok(!assess({scrolled:true}).proof);
  assert.ok(!assess({tree:xml(labels.map(s=>s.replace('面授','在线')))}).proof);
  assert.ok(!assess({receipt:{...receipt,cents:92300}}).proof);
  assert.ok(!assess({receipt:{...receipt,courses:['【在线】美育-基础']}}).proof);
  assert.ok(!assess({lines:lines.map(l=>({...l,label:l.label.replace('2,250','2,251')}))}).proof);
});
test('assertion channel rejects stale frames, unrelated pages, protected screens and all taps',async()=>{
  let current=tree,ops=[];
  const api=assertionDevice({lease:exclusiveDevice(),context:()=>({phase:'assertion'}),enabled:()=>true,allowedPage:orderPage,
    device:{session:()=>1,context:()=> 'NATIVE_APP',uncertain:()=>false,tools:()=>({visual:async op=>{ops.push(op);return current;}})}});
  const frame=await api.capture();assert.ok(frame.scrollable);assert.equal(api.operate,undefined);
  current=tree.replace('立即支付','已失效');assert.equal(await api.scroll(frame.state),false);
  current=tree.replace('我的订单','我的');assert.equal(await api.capture(),undefined);
  current=tree+'<XCUIElementTypeAlert visible="true"/>';assert.equal(await api.capture(),undefined);
  assert.deepEqual([...new Set(ops)],['tree']);
});
test('model choices cannot pass a failed assertion, scrolling never combines frames',async()=>{
  let scrolls=0,reads=0;
  const run=async action=>reviewAssertion({record:{frames:[],decisions:[]},query:async()=>({}),device:{capture:async()=>({tree,lines,state:++reads,scrollable:true}),scroll:async()=>{scrolls++;return true;}},decide:async()=>action,assess:frame=>assess({...frame,lines:frame.scrolled?lines:[]})});
  assert.equal(await run('pass'),false);assert.equal(scrolls,0);
  assert.equal(await run('scroll-down'),false);assert.equal(scrolls,2);
});

test('subject suffix is accepted only with a matching tag from the H5 receipt',()=>{
  const expected={...receipt,courses:['美育'],subjectTags:['基础']};
  const result=assess({receipt:expected});assert.ok(result.proof);
  assert.equal(result.summary.native[1].courses[0],'subject-tag');
  assert.ok(hasNewUnpaid(result.baseline,result.cards,expected));
  assert.ok(!assess({receipt:{...expected,subjectTags:['其他']}}).proof);
  assert.ok(!assess({receipt:{...expected,courses:['美育寒假']}}).proof);
  assert.ok(!assess({receipt:expected,previous:[{labels:['【面授】美育–基础'],cents:225000}]}).proof);
});

test('review stops once the original check independently succeeds; no model needed',async()=>{
  const record={frames:[],decisions:[]};
  const ok=await reviewAssertion({record,device:{capture:async()=>({tree,lines,image:Buffer.from('masked')})},
    query:async()=>({}),decide:assert.fail,assess});
  assert.ok(ok);assert.equal(record.result,'verified');assert.equal(record.frames.length,1);
  assert.doesNotMatch(JSON.stringify(record),/XCUIElement|masked/);
});

test('assertion Agent can collect more evidence and classify but never override a check',async()=>{
  const {suiteAgent}=await import('../agent/suite-agent.mjs');
  const {aiScheduler}=await import('../agent/ai-scheduler.mjs');
  const replies=['scroll-down','classify:LOCATOR_ERROR','pass'];
  const business={begin:()=>({}),explain(){},report:async()=>({evidence:[{correlated:true,operation:'OrderList'},{correlated:false,operation:'other'}]})};
  const agent=suiteAgent({suite:{id:'orders'},proactive:false,business,scheduler:aiScheduler(),log(){},connect:async()=>({async decide({summary}){
    assert.equal(summary.phase,'assertion-review');assert.equal(summary.events.length,1);
    assert.ok(!summary.actions.includes('tap:1'));assert.ok(!summary.actions.includes('pass'));
    return {action:replies.shift(),tokens:1};
  }})});
  await agent.begin({id:'cart',title:'orders'},{});
  const review=()=>agent.reviewEvidence({actions:['scroll-down','read-again','tap:1','pass']});
  assert.equal(await review(),'scroll-down');assert.equal(await review(),'classify:LOCATOR_ERROR');
  await assert.rejects(review(),{code:'IOS_CODEX_BLOCKED'});
});

test('original order wait runs to failure before a verified native/OCR review and no second submission',async()=>{
  const {createPendingPayment}=await import('../学什么测试用例仓库/pages/pending-payment.mjs');
  let clock=0,clicked=0,reviews=0;
  const source=xml([...labels].reverse());
  const request=Object.assign(async(method,path)=>{
    assert.equal(method,'GET');assert.equal(path,'/source');return source;
  },{reviewAssertion:async({assess,allowedPage})=>{
    reviews++;assert.ok(allowedPage(tree));return assess({tree,lines}).proof;
  }});
  const pending=createPendingPayment({navigation:{backToTabs:async()=>{}},request,mobile:async()=>({bundleId:'com.student.learnwhat'}),now:()=>clock+=16000,openMyTab:async()=>{},
    find:async()=> 'pending',command:async id=>{assert.equal(id,'pending');clicked++;},beginPage(){},note(){}});
  await pending.verifyNew([],receipt);assert.equal(reviews,1);assert.equal(clicked,1);
  await assert.rejects(pending.verifyNew([],{...receipt,cents:500}),{code:'ERR_ASSERTION'});
  assert.equal(reviews,2);assert.equal(clicked,2);
});

import {inspectFailure} from '../agent/assertion-review.mjs';
function scrollFixture(kind){
  const f={ops:[],phase:'assertion',current:'NATIVE_APP',offset:0};
  const root='<XCUIElementTypeApplication visible="true" x="0" y="0" width="500" height="900"/>';
  f.tree=root+(kind==='native'?'<XCUIElementTypeScrollView visible="true" x="0" y="0" width="500" height="900"/>':
    `<XCUIElementTypeWebView visible="true" x="0" y="${kind==='mixed'?150:0}" width="500" height="${kind==='mixed'?650:900}"/>`);
  const api={async visual(op,...args){
    if(op==='tree')return f.tree;
    if(op==='read')return {page:'/unknown',key:`page-${f.offset}`,width:500,height:900,rows:[],modal:f.modal};
    f.ops.push([op,...args]);f.offset++;return true;
  },async invoke(name,args){
    if(name==='get_webviews')return {webviews:[{id:'WEBVIEW_1'}]};
    assert.equal(name,'switch_context');f.current=args.id;
  }};
  f.device=assertionDevice({lease:exclusiveDevice(),enabled:()=>true,context:()=>({phase:f.phase,stepId:'unknown'}),
    device:{session:()=>1,context:()=>f.current,uncertain:()=>false,tools:()=>api}});
  return f;
}
for(const kind of ['native','web','mixed'])test(`generic assertion scroll on ${kind} is scoped to the current step and viewport`,async()=>{
  const f=scrollFixture(kind);
  const frame=await f.device.capture();assert.equal(frame.surface,kind);assert.ok(frame.scrollable);
  assert.equal(await f.device.scroll(frame.state,'tap:0'),false);
  assert.equal(await f.device.scroll(frame.state,'up'),true);
  assert.equal(await f.device.scroll(frame.state,'up'),false);
  assert.equal(f.current,'NATIVE_APP');assert.equal(f.ops.length,1);
  if(kind==='native')assert.ok(f.ops[0][1].toY>f.ops[0][1].fromY);
  else assert.ok(f.ops[0].at(-1)[1]<0);
  const next=await f.device.capture();f.phase='handoff';assert.equal(await f.device.scroll(next.state,'down'),false);
});
test('horizontal scroll in a mixed WebView, no gesture on a modal or a replaced frame',async()=>{
  const f=scrollFixture('mixed');const frame=await f.device.capture();f.offset++;
  assert.equal(await f.device.scroll(frame.state,'left'),false);
  for(const direction of ['left','right']){
    const fresh=await f.device.capture();assert.ok(await f.device.scroll(fresh.state,direction));
    const [axis,delta]=f.ops.at(-1).at(-1);assert.equal(axis,'scrollLeft');assert.equal(delta>0,direction==='right');
  }
  f.modal=true;assert.equal((await f.device.capture()).scrollable,false);assert.equal(f.ops.length,2);
});
test('failed assertion collects a second viewport, can only classify and never changes the verdict',async()=>{
  const f=scrollFixture('web');const record={frames:[],decisions:[]};
  const result=await inspectFailure({device:f.device,record,log(){},failure:'assertion',decide:async({actions})=>{
    assert.ok(actions.includes('scroll-down'));assert.ok(!actions.includes('pass'));
    return f.offset?'classify:LOCATOR_ERROR':'scroll-down';
  }});
  assert.equal(result.classification,'LOCATOR_ERROR');assert.equal(result.ok,undefined);
  assert.equal(record.frames.length,2);assert.equal(f.ops.length,1);
});

test('only a single informational H5 notice may be dismissed during evidence collection',async()=>{
  const f=scrollFixture('web');
  const root='<XCUIElementTypeApplication visible="true" x="0" y="0" width="500" height="900"/>';
  const device={session:()=>1,context:()=> 'NATIVE_APP',uncertain:()=>false,tools:()=>({
    async invoke(name,args){if(name==='get_webviews')return {webviews:[{id:'WEBVIEW_3'}]};f.current=args.id;},
    async visual(op){
      if(op==='tree')return root+'<XCUIElementTypeWebView visible="true" x="0" y="0" width="500" height="900"/>';
      if(op==='read')return {page:'/any',key:f.notice,width:500,height:900,modal:true,notice:f.notice,
        rows:[{label:'我知道了',role:'button',clickable:true,dialog:true,x:100,y:200,width:100,height:50}]};
      assert.equal(op,'click');f.ops.push(op);return true;
    }
  })};
  const api=assertionDevice({device,lease:exclusiveDevice(),context:()=>({phase:'assertion'}),enabled:()=>true});
  f.notice='确认付款我知道了';assert.equal((await api.capture()).canDismiss,false);
  f.notice='内容已更新我知道了';const a=await api.capture();assert.ok(a.canDismiss);
  f.notice='删除订单我知道了';assert.equal(await api.dismiss(a.state),false);
  f.notice='内容已更新我知道了';const b=await api.capture();assert.ok(await api.dismiss(b.state));
  assert.equal(await api.dismiss(b.state),false);assert.deepEqual(f.ops,['click']);
});
