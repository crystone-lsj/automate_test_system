import test from 'node:test';
import assert from 'node:assert/strict';
import {scanList} from '../evidence/list-scanner.mjs';
import {verificationSession} from '../verification/assertion-engine.mjs';
import {reviewAssertion} from '../agent/assertion-review.mjs';
import {orderViewport,orderCheck} from '../学什么测试用例仓库/verification/parent-payment.mjs';
import {createPendingPayment} from '../学什么测试用例仓库/pages/pending-payment.mjs';
import {inspectOrders} from '../学什么测试用例仓库/pages/order-evidence.mjs';

const receipt={courses:['【线下】一年级寒假S'],subjectTags:['科学思维'],cents:210000};
const target={labels:['【线下】一年级寒假S–科学思维'],cents:210000};
const fourth={labels:['【面授】L8美育2z定制班-美育'],cents:225000};
const old=[{labels:['【在线】六年级寒假S+-思维'],cents:92300},{labels:['【在线】五年级寒假S+-思维'],cents:92400}];
const lines=(rows,offset=0)=>rows.flatMap(({labels,cents},i)=>[...labels,`共1个课程 应付款：¥${(cents/100).toFixed(2)}`,'立即支付'].map((label,j)=>({label,confidence:1,y:140+i*270+[0,143,190][j]-offset}))).filter(l=>l.y>=110 && l.y<=860);
const xml=items=>'<XCUIElementTypeApplication width="414" height="900"/><XCUIElementTypeTable visible="true" x="0" y="110" width="414" height="790"/>'+['我的订单','待付款',...items].map((v,i)=>`<XCUIElementTypeStaticText visible="true" x="20" y="${v.y??i*50}" height="25" width="260" label="${v.label??v}"/>`).join('');
function device(rows,{offset=0,step=210}={}){
  const bottom=Math.max(0,rows.length*270-760);
  return {capture:async()=>({tree:xml(lines(rows,offset)),height:900,scrollable:true,page:'orders',state:offset}),
    scroll:async(state,direction)=>{assert.equal(state,offset);offset=Math.max(0,Math.min(bottom,offset+(direction==='down'?step:-step)));return true;}};
}
const scan=(rows,config)=>scanList({device:device(rows,config),extract:orderViewport,settleMs:0});
test('iPhone: rewind from lower viewport, collect the third and fourth orders without network evidence',async()=>{
  const before=await scan(old),third=await scan([...old,target]),after=await scan([...old,target,fourth],{offset:320});
  for(const view of [before,third,after])assert.equal(view.complete,true,view.reason);
  assert.deepEqual(after.rows,[...old,target,fourth]);
  assert.equal(orderCheck(before,third,receipt).status,'PASS');
  assert.equal(orderCheck(third,after,{courses:['【面授】L8美育2z定制班'],subjectTags:['美育'],cents:225000}).status,'PASS');
});
test('ten old orders and a new bottom card, gaps and ambiguous overlap cannot prove completeness',async()=>{
  const rows=Array.from({length:10},(_,i)=>({labels:[`【面授】班${i}`],cents:10000+i}));
  const full=await scan([...rows,target]);
  assert.ok(full.complete,full.reason);assert.deepEqual(full.rows,[...rows,target]);
  assert.equal((await scan(rows,{step:1000})).complete,false);
  assert.equal((await scan(Array(6).fill(target))).complete,false);
});
test('target-only alignment accepts clipped unrelated history but rejects conflicting payment evidence',()=>{
  const native=lines([...old,target],50),ocr=lines([...old,target],50).slice(2);
  const options={tree:xml(native),previous:old,lines:ocr,receipt,scrolled:true,baselineComplete:true};
  const r=inspectOrders(options);assert.ok(r.proof);assert.deepEqual(r.summary.native.at(-1).titles,target.labels);
  assert.ok(!inspectOrders({...options,baselineComplete:false}).proof);
  assert.ok(!inspectOrders({...options,lines:ocr.slice(0,-1)}).proof);
  assert.ok(!inspectOrders({...options,previous:[target]}).proof);
});
test('registered strategies only, no evidence-less model verdict, locator diagnosis rechecks once',async()=>{
  const before=await scan(old),after=await scan([...old,target]);let scans=0;
  const session=verificationSession({strategies:{'scan-full-list':async()=>{scans++;return after;}},verify:view=>orderCheck(before,view,receipt)});
  await assert.rejects(session.run('PASS'),/未授权/);
  const record={decisions:[],frames:[]};
  assert.equal(await reviewAssertion({device:{capture:async()=>({lines:[]})},decide:async()=> 'classify:LOCATOR_ERROR',
    query:async()=>({}),assess:()=>({proof:false,summary:{}}),record,recheck:()=>session.run('scan-full-list')}),true);
  assert.equal(scans,1);assert.deepEqual(record.decisions,['scan-full-list']);
});
test('pending page hooks use the full baseline and only resolve the original write once',async()=>{
  let rows=[...old,target],confirmed=0,clicks=0;
  const request=Object.assign(async()=>xml(lines(rows)),{verificationSession,scanList:()=>scan(rows),
    resolveWrite:key=>{assert.equal(key,'place-order');confirmed++;},reviewAssertion:assert.fail});
  const page=createPendingPayment({navigation:{backToTabs:async()=>{}},request,mobile:async()=>({bundleId:'com.student.learnwhat'}),beginPage(){},note(){},openMyTab:async()=>{},find:async()=> '待付款',command:async key=>{assert.equal(key,'待付款');clicks++;}});
  const previous=await page.snapshot();assert.equal(previous.rows.length,3);
  rows=[...rows,fourth];await page.verifyNew(previous,{courses:['【面授】L8美育2z定制班'],subjectTags:['美育'],cents:225000});
  assert.equal(confirmed,1);assert.equal(clicks,2);
});
test('H5 and mixed views use the scroll container bounds, including a lazy loading state',async()=>{
  for(const surface of ['web','mixed']){
    let offset=100,loading=true;
    const device={capture:async()=>{
      if(loading){loading=false;return;}
      return {surface,state:offset,scrollable:true,web:{listBounds:{atStart:offset===0,atEnd:offset===200,offset}}};
    },scroll:async(state,dir)=>{assert.equal(state,offset);offset+=dir==='up'?-100:100;return true;}};
    const snapshot=await scanList({device,settleMs:0,extract:frame=>({top:true,bottom:true,marks:[0,1,2].map(i=>{
      const item=i+frame.state/100;return {key:String(item),item:{id:item},y:100*i};
    })})});
    assert.equal(snapshot.complete,true);assert.deepEqual(snapshot.rows.map(r=>r.id),[0,1,2,3,4]);
  }
});
test('missing or ambiguous baseline cannot be promoted by a model or a single matching screenshot',async()=>{
  const before={rows:[],complete:false,reason:'ambiguous-overlap'};
  const request=Object.assign(async()=>xml(lines([target])),{verificationSession,scanList:()=>scan([target]),
    resolveWrite:assert.fail,reviewAssertion:async({assess})=>assess({tree:xml(lines([target])),lines:lines([target]),correlated:true}).proof});
  const page=createPendingPayment({navigation:{backToTabs:async()=>{}},request,mobile:async()=>({bundleId:'com.student.learnwhat'}),beginPage(){},note(){},openMyTab:async()=>{},find:async()=> '待付款',command:async()=>{}});
  await assert.rejects(page.verifyNew(before,receipt),{code:'EVIDENCE_INCOMPLETE'});
});

test('snapshot history is isolated, immutable to readers and never includes raw orders or device data',async()=>{
  const {snapshots}=await import('../evidence/snapshots.mjs');
  const a=snapshots(),b=snapshots();
  a.capture('orders-before',{complete:true,count:2,rows:old,orderId:'secret',phone:'private',tree:'xml'});
  const history=a.read();assert.deepEqual(Object.keys(history[0]),['stage','at','count','complete']);
  history[0].count=10;assert.equal(a.read()[0].count,2);assert.deepEqual(b.read(),[]);
});

test('one payable total per order, even when WDA repeats each payment button as child text',async()=>{
  const collect=async rows=>{
    const tree=xml(lines(rows)).replace(/<XCUIElementTypeStaticText [^>]*label="立即支付"\/>/g,tag=>
      tag.replace('StaticText','Button')+tag.replace(/ y="(\d+)"/,(_,y)=>` y="${Number(y)+4}"`));
    const frame={tree,height:900,page:'orders',scrollable:true,state:'same'};
    return scanList({device:{capture:async()=>frame,scroll:async()=>true},extract:orderViewport,settleMs:0});
  };
  const before=await collect(old.slice(0,1)),after=await collect(old);
  assert.ok(before.complete && after.complete);
  assert.deepEqual(before.rows,old.slice(0,1));assert.deepEqual(after.rows,old);
  assert.equal(orderCheck(before,after,{courses:['【在线】五年级寒假S+'],subjectTags:['思维'],cents:92400}).status,'PASS');
  assert.deepEqual((await collect([target,target])).rows,[target,target]);
});

// The iPhone report had three old cards, including two orders at ¥924.00.
const priorOrders=[...old,{labels:['【在线】五年级寒假C+-思维'],cents:92400}];
const newOrder={labels:['【在线】六年级寒假C+-思维'],cents:92400};
const newReceipt={courses:['【在线】六年级寒假C+'],subjectTags:['思维'],cents:92400};
function searchPage(initial,device){
  const checks=[],effects=[];
  const request=Object.assign(async(method,path)=>{
    assert.equal(method,'GET');assert.equal(path,'/source');effects.push('read');
    return xml(lines(initial));
  },{
    scanList:options=>{effects.push('scan');assert.ok(device);return scanList({...options,device,settleMs:0});},
    verificationSession:options=>verificationSession({...options,record:v=>checks.push(v)}),
    resolveWrite:key=>effects.push(key),createdOrder:assert.fail,reviewAssertion:assert.fail,
  });
  const page=createPendingPayment({navigation:{backToTabs:async()=>{}},request,recognize:assert.fail,mobile:async()=>({bundleId:'com.student.learnwhat'}),
    beginPage(){},note(){},openMyTab:async()=>{},find:async()=> '待付款',command:async key=>assert.equal(key,'待付款')});
  return {page,checks,effects};
}
test('a first-screen hit reuses the entry read and skips scanning, OCR, model and transaction lookup',async()=>{
  const {page,checks,effects}=searchPage([newOrder,...old]);
  await page.verifyNew({rows:priorOrders,complete:true},newReceipt);
  assert.deepEqual(effects,['read','place-order']);assert.equal(checks.length,1);
  assert.equal(checks[0].status,'PASS');assert.equal(checks[0].moves,0);
});
test('3 → 4: stop on the first complete target even with a clipped old card and no end marker',async()=>{
  let moved=false,reads=0;
  const device={capture:async()=>{
    reads++;assert.ok(reads<=3,'unexpected read after match');
    const items=moved?lines([priorOrders[2],newOrder],100):lines(priorOrders);
    return {tree:xml(items),height:900,page:'orders',scrollable:true,state:moved};
  },scroll:async(_,direction)=>{assert.equal(direction,'down');assert.equal(moved,false);moved=true;return true;}};
  const {page,checks,effects}=searchPage(priorOrders,device);
  await page.verifyNew({rows:priorOrders,complete:true},newReceipt);
  assert.deepEqual(effects,['read','scan','place-order']);assert.equal(checks.length,1);
  const [check]=checks;
  assert.equal(check.status,'PASS');assert.equal(check.beforeMatches,0);assert.equal(check.afterMatches,1);
  assert.equal(check.moves,1);assert.equal(check.afterComplete,false);assert.equal(reads,3);
});
test('no extra match when the same old card is seen again, or payment is disabled',async()=>{
  const before={rows:[newOrder],complete:true};
  const stopWhen=rows=>orderCheck(before,{rows,complete:false},newReceipt).status==='PASS';
  const result=await scanList({device:device([newOrder,...old]),extract:orderViewport,stopWhen,settleMs:0});
  assert.equal(result.reason,'target-not-seen');assert.equal(result.complete,false);
  assert.equal(stopWhen([newOrder,{...newOrder,payable:false}]),false);
  assert.equal(stopWhen([newOrder,newOrder]),true);
});
