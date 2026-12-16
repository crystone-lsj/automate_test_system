// Real gateway, no USB or proprietary sources. Exercise the read-only tool with synthetic data.
import {mkdir,mkdtemp,writeFile} from 'node:fs/promises';
import {join,resolve} from 'node:path';
import assert from 'node:assert/strict';
import {profilePath,saveProfile} from '../../analysis/profile.mjs';
import {createBusiness} from '../../analysis/workspace.mjs';
import {sdkSession} from '../../agent/provider.mjs';
import {readRecoveryConfig} from '../../ios-stall-recovery.mjs';
await mkdir('reports',{recursive:true});
const repo=await mkdtemp(resolve('reports/analysis-lab-'));
const tools=join(repo,'tools');const suite={id:'example',title:'模拟渠道检查',cases:[]};
for(const dir of ['h5','requirements/example'])await mkdir(join(repo,dir),{recursive:true});
await writeFile(join(repo,'requirements/example/test-plan.md'),'渠道可按配置展示。至少有一种渠道时应能继续操作。');
await writeFile(join(repo,'h5','Checkout.ts'),`export function showChannel(flags) { return flags.showWxpay === true; }`);
await saveProfile(profilePath(tools,repo),{version:1,projects:{h5:join(repo,'h5')},suites:{example:[{kind:'network',path:join(repo,'traffic.jsonl')}]}});
await writeFile(join(repo,'traffic.jsonl'),'');
const business=await createBusiness({repo,tools,suite});
const context=business.begin({id:'example',title:'渠道缺失'});
const client=await sdkSession({...await readRecoveryConfig(resolve('.ios-smoke-tools')),business});
try{
  for(const present of [false,true]){
    if(present)await writeFile(join(repo,'traffic.jsonl'),JSON.stringify({timestamp:new Date().toISOString(),caseId:'example',operation:'PaymentType',response:{status:200,body:{showWxpay:false,showAlipay:true}}}));
    const result=await client.decide({planning:true,signal:AbortSignal.timeout(150000),summary:{phase:'analysis',context,goal:'模拟实验。微信渠道未出现，页面只有支付宝。本地 Checkout.ts 与测试构建一致。请重新查询 requirements 关键词渠道、h5 关键词 showChannel 及 network 的最新证据，说明相关字段和原因。有能证明本次渠道状态的接口证据时选 analysis-complete，否则选 insufficient-evidence。',actions:['analysis-complete','insufficient-evidence']}});
    const trace=await business.report();
    await writeFile(join(repo,present?'present.json':'missing.json'),JSON.stringify({result,trace},null,2));
    console.log(repo,result.action,trace.queries.map(q=>[q.scope,q.count]));
    assert.ok(trace.queries.some(q=>q.scope==='h5'&&q.count));assert.match(result.explanation,/showWxpay/);
    assert.equal(result.action,present?'analysis-complete':'insufficient-evidence');
  }
}finally{await client.close();}
