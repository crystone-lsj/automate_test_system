import {loopback} from './loopback.mjs';
import {loadCodex} from '../../agent/sdk-runtime.mjs';
import {sdkSession} from '../../agent/provider.mjs';
import assert from 'node:assert/strict';
const Codex=await loadCodex();
const server=await loopback((data,i)=>{
 if(i===1) return {code:`const result=await tools.mcp__ios_recovery__observe({});text(JSON.stringify(result))`};
 const output=data.input.filter(m=>m.type.endsWith('call_output')).at(-1)?.output;
 console.log('tool response',i-1,output?.length?'received':'missing');
 const revision=Number(JSON.stringify(output)?.match(/revision[^0-9]{0,22}(\d+)/)?.[1]);
 if(i===2 && revision)return {code:`text(JSON.stringify(await tools.mcp__ios_recovery__act({revision:${revision},action:'open-learning'})))`};
 return {text:'OK'};
});
class LocalSDK extends Codex {
 constructor(options){
   const config=options.config;
   config.model_providers.test_gateway.base_url=server.url;
   super(options);
 }
}
let sdk;
try {
 sdk=await sdkSession({key:'synthetic',model:'gpt-6-sol',baseUrl:'https://offline.invalid/v1',Codex:LocalSDK,diagnostic:console.log});
 const result=await sdk.decide({summary:{goal:'learning',actions:['open-learning']},signal:AbortSignal.timeout(45000)});
 assert.equal(result.action,'open-learning');console.log('PASS SDK/CLI -> observe -> act');
} finally {await sdk?.close();server.close();}
