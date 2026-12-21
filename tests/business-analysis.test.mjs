import test from 'node:test';
import assert from 'node:assert/strict';
import {mkdir,mkdtemp,realpath,rm,writeFile,readFile,symlink,stat} from 'node:fs/promises';
import {join,resolve} from 'node:path';
import {tmpdir} from 'node:os';
import {spawn} from 'node:child_process';
import {once} from 'node:events';
import {source,profilePath,loadProfile,bind,saveProfile,remote} from '../analysis/profile.mjs';
import {createBusiness} from '../analysis/workspace.mjs';
import {evidenceReader} from '../analysis/evidence.mjs';
import {extractRules} from '../analysis/readers.mjs';
const suite={id:'pay',title:'家长缴费',cases:[{id:'cart',title:'购物车支付'}]};
async function lab(t){
 const repo=await realpath(await mkdtemp(join(tmpdir(),'evidence-')));t.after(()=>rm(repo,{recursive:true,force:true}));
 const tools=join(repo,'.ios-smoke-tools'),file=profilePath(tools,repo),p=await loadProfile(file);
 for(const dir of ['requirements/pay','h5','ios','flows'])await mkdir(join(repo,dir),{recursive:true});
 await writeFile(join(repo,'suites.yaml'),'schema: 1\nsuites: {pay: [cart]}');
 await writeFile(join(repo,'migration.yaml'),'suites: {pay: {cases: [{id: cart, expect: 购物车支付}]}}');
 await writeFile(join(repo,'requirements/pay/test-plan.md'),'必须核对渠道。禁止重复下单。若只有一个渠道则跳过切换。');
 return {repo,tools,file,p,suite};
}
test('terminal persists first intake, reuses it automatically and keeps natural language attachments temporary',async t=>{
 const f=await lab(t);const doc=join(f.repo,'product details.md');await writeFile(doc,'渠道约束');
 async function enter(inputs){const path=join(f.repo,'task.json');const child=spawn(process.execPath,[resolve('analysis/terminal.mjs'),path],{cwd:f.repo,env:{PATH:process.env.PATH,IOS_TEST_CASE_REPO:f.repo}});const exit=once(child,'close');child.stdin.end(inputs.join('\n')+'\n');assert.equal((await exit)[0],0);return JSON.parse(await readFile(path,'utf8'));}
 await enter(['2','1','测试支付','1',doc,'2','https://www.figma.com/design/ABC/main?node-id=12-3','3',join(f.repo,'ios'),'4',join(f.repo,'h5'),'5','git@example.invalid:team/source.git','']);
 const initial=await readFile(f.file,'utf8');assert.equal((await stat(f.file)).mode&0o777,0o600);
 const auto=await enter(['','']);assert.equal(auto.goal,'测试支付');assert.equal((await loadProfile(f.file)).suites.pay.length,3);
 const temporary=await enter(['3','核对付款 https://a.feishu.cn/wiki/ABC123','1','']);
 assert.equal(temporary.oneTime[0].kind,'feishu');assert.equal(temporary.suite,'pay');assert.equal(await readFile(f.file,'utf8'),initial);
});
test('read-only index limits by root and suffix and omits credential lines, symlinks and test fixtures',async t=>{
 const f=await lab(t),root=join(f.repo,'h5');
 await writeFile(join(root,'View.vue'),'paymentOptions\npassword=not-for-model\nshowWxpay\n');
 await writeFile(join(root,'secret.ts'),'showWxpay secret');await writeFile(join(f.repo,'outside.ts'),'private-data');
 await symlink(join(f.repo,'outside.ts'),join(root,'link.ts'));bind(f.p,'pay',await source('h5',root));await saveProfile(f.file,f.p);
 const ws=await createBusiness(f);const result=await ws.query({scope:'h5',keyword:'showWxpay'});
 assert.ok(result.results.some(r=>r.line===3));assert.doesNotMatch(JSON.stringify(result),/not-for-model|secret|outside/);
 for(const path of ['../outside.ts','link.ts','secret.ts'])assert.deepEqual((await ws.query({scope:'h5',path})).results,[]);
 assert.throws(()=>remote('https://foo:token@example.com/repo.git'));
});
test('documents are versioned and unavailable offline, extracted constraints remain candidates',async t=>{
 const f=await lab(t);const src=join(f.repo,'requirements/pay/sources.json');await writeFile(src,JSON.stringify([{type:'prd',url:'https://test.feishu.cn/wiki/Abc',revision:'1'}]));
 const ws=await createBusiness({...f,fetchDocument:async()=>({text:'必须按实际渠道验证。',revision:'2'})});
 assert.match(ws.catalog().find(e=>e.kind==='feishu').status,/1 → 2/);
 assert.ok(ws.begin(suite.cases[0]).candidateRules.every(r=>r.status==='candidate'));
 const offline=await createBusiness({...f,offline:true,fetchDocument:assert.fail});assert.match(offline.catalog()[1].status,/离线/);
 assert.deepEqual(extractRules('若需要测试。必须确认。禁止下单。','local').map(r=>r.type),['conditional','acceptance','prohibited']);
});
test('HAR and logs use allowlisted fields; historical events cannot prove a current order',async t=>{
 const read=evidenceReader(),data={log:{entries:[{request:{url:'https://example.invalid/PaymentType?secret=hidden'},response:{status:200,content:{text:JSON.stringify({appendData:JSON.stringify({XSM_APP:{showWxpay:false,showAlipay:true,phone:'sensitive'}})})}}}]}};
 const rows=read(JSON.stringify(data),'network');assert.deepEqual(rows[0].fields,{showWxpay:false,showAlipay:true});assert.doesNotMatch(JSON.stringify(rows),/hidden|sensitive/);
 const f=await lab(t),log=join(f.repo,'data.jsonl');await writeFile(log,'');bind(f.p,'pay',await source('network',log));await saveProfile(f.file,f.p);
 const ws=await createBusiness(f);ws.begin(suite.cases[0]);const since=Date.now();
 const item=op=>({operation:op,caseId:'cart',timestamp:new Date().toISOString(),orderId:'order-12345678'});
 await writeFile(log,JSON.stringify([item('PlaceOrder'),{...item('OrderList'),caseId:'other'}]));
 assert.equal((await ws.report()).correlations.orderInList,'unknown');
 await writeFile(log,JSON.stringify([item('PlaceOrder'),item('OrderList')]));const report=await ws.report();
 assert.equal(report.correlations.orderInList,'matched');assert.doesNotMatch(JSON.stringify(report),/order-12345678/);
 assert.deepEqual(await ws.createdOrder(since),{key:ws.orderKey('order-12345678'),listed:true});
 assert.equal(await ws.createdOrder(Date.now()+10000),undefined);
 await writeFile(log,JSON.stringify([item('PlaceOrder'),{...item('PlaceOrder'),orderId:'another-12345678'}]));
 assert.equal(await ws.createdOrder(since),undefined);
 assert.equal(read('bridgeError phone=private','logs')[0].operation,'bridgeError');
});
test('standalone draft accepts a new PRD without an IPA and a Figma node with a temporary local alternative',async t=>{
  const f=await lab(t);const doc=join(f.repo,'new.md');await writeFile(doc,'必须核对退款入口。');
  const proc=spawn(process.execPath,[resolve('analysis/terminal.mjs'),'--manage'],{cwd:f.repo,env:{PATH:process.env.PATH,IOS_TRACE_OFFLINE:'1',IOS_TEST_CASE_REPO:f.repo}});
  let output='';proc.stdout.on('data',s=>output+=s);const end=once(proc,'close');proc.stdin.end(`2\nnew\n退款需求\n\n1\n${doc}\n2\nhttps://www.figma.com/design/ABC/main?node-id=9-2\n\n退款\n\n`);assert.equal((await end)[0],0);
  assert.match(output,/必须核对退款入口/);const profile=await loadProfile(f.file);assert.equal(profile.drafts.length,1);
  const ws=await createBusiness({...f,suite:{...profile.drafts[0],cases:[]},fetchDrawing:async url=>({text:url.endsWith('9-2')?'退款按钮':'wrong',revision:'rev'})});
  assert.equal((await ws.query({scope:'design',keyword:'退款'})).results[0].text,'退款按钮');
});
test('production report keeps the original failure and shows sources, query references and diagnostic explanation',async t=>{
  const f=await lab(t),report=join(f.repo,'report.xml'),html=join(f.repo,'index.html');
  const ws=await createBusiness(f);ws.begin(suite.cases[0]);ws.step('checkout');await ws.query({scope:'requirements',keyword:'渠道'});ws.explain('未找到本次配置记录');
  const business={...await ws.report(),analysis:'INSUFFICIENT_EVIDENCE'};
  const details={codex:{recovery:{calls:1,tokens:5,business}}};
  await writeFile(report,`<testsuite tests="1" failures="1"><testcase name="模拟缴费" kind="business" category="business"><failure message="原断言失败"/><system-out>${JSON.stringify(details)}</system-out></testcase></testsuite>`);
  const proc=spawn('python3',[resolve('ios-report.py'),report,html,'mock','1']);assert.equal((await once(proc,'close'))[0],0);
  const text=await readFile(html,'utf8');for(const s of ['原断言失败','test-plan.md:1','未找到本次配置记录','INSUFFICIENT_EVIDENCE'])assert.ok(text.includes(s));
});

test('homework exploration can query iOS, H5 and cases through both SDK MCP channels',async t=>{
  const {createInterface}=await import('node:readline');
  const {sdkSession}=await import('../agent/provider.mjs');
  const f=await lab(t);
  const homework={id:'after-class-homework',title:'课后作业',cases:[{id:'hw-01',title:'作业详情'}]};
  for(const [kind,name] of [['ios','HomeworkVC.m'],['h5','HomeworkDetail.vue'],['flows','check.yaml']]){
    const folder=join(f.repo,kind);
    await writeFile(join(folder,name),'// 作业详情\nconst field = "lessonName";\npassword=do-not-send');
    if(kind!=='flows')bind(f.p,'pay',await source(kind,folder));
  }
  await saveProfile(f.file,f.p);
  const business=await createBusiness({...f,suite:homework,offline:true});business.begin(homework.cases[0]);
  class SDK{
    constructor({config}){this.config=config;}
    startThread(){return {run:async prompt=>{
      assert.match(prompt,/query_business/);
      const {ios_device,ios_recovery}=this.config.mcp_servers;
      const {command,args}=ios_device??ios_recovery;
      const proc=spawn(command,args,{stdio:['pipe','pipe','ignore']});
      const output=createInterface({input:proc.stdout})[Symbol.asyncIterator]();let id=0;
      async function rpc(method,params){proc.stdin.write(JSON.stringify({jsonrpc:'2.0',id:++id,method,params})+'\n');return JSON.parse((await output.next()).value).result;}
      const tool=(name,args={})=>rpc('tools/call',{name,arguments:args});
      const query=async args=>JSON.parse((await tool('query_business',args)).content[0].text);
      try{
        const tools=(await rpc('tools/list')).tools;
        assert.ok(tools.find(t=>t.name==='query_business').annotations.readOnlyHint);
        if(ios_device){assert.ok((await tool('query_business',{scope:'logs'})).isError);assert.ok(!tools.some(t=>t.name==='query_figma'));}
        const revision=ios_device?null:JSON.parse((await tool('observe')).content[0].text).revision;
        for(const scope of ['ios','h5','cases']){
          const {results}=await query({scope,keyword:'作业详情 lessonName'});
          assert.ok(results.length>0);
          const context=await query({scope,path:results[0].path,line:2});
          assert.match(context.results[0].text,/lessonName/);assert.doesNotMatch(JSON.stringify(context),/do-not-send/);
          assert.deepEqual((await query({scope,path:'../outside.m',line:1})).results,[]);
        }
        if(!ios_device)await tool('act',{revision,action:'read-again'});
        return {usage:{input_tokens:1,output_tokens:1}};
      }finally{proc.stdin.end();}
    }};}
  }
  const config={business,Codex:SDK,key:'mock',model:'fake',baseUrl:'https://example.invalid'};
  const main=await sdkSession(config);
  try{await main.decide({planning:true,summary:{phase:'coverage',actions:['read-again']},signal:AbortSignal.timeout(5000)});}finally{await main.close();}
  const device={events:[],call:assert.fail,close(){}};
  const session=await sdkSession({...config,device});
  try{assert.equal((await session.run({goal:'检查作业',verify:async()=>false})).verified,false);}finally{await session.close();}
  assert.deepEqual(device.events,[]);
  const {queries}=await business.report();
  assert.equal(queries.filter(q=>q.origin==='planner').length,9);
  assert.equal(queries.filter(q=>q.origin==='device-agent').length,9);
});
