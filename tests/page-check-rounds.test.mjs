import test from 'node:test';
import assert from 'node:assert/strict';
import {faultRuntime} from '../agent/fault-runtime.mjs';
import {poll} from '../学什么测试用例仓库/pages/poll.mjs';

function fixture({values,scroll,notice}){
  const events=[];
  const recovery={discoverOnSuccess:false,handled:()=>false,
    interaction:async()=>{
      if(!notice)return false;
      notice=false;events.push('dismiss');return true;
    },
    async search({round,check}){
      if(!scroll)return {};
      events.push(`scroll-${round}`);return {result:await check()};
    },
    async fault(error,options){
      assert.equal(options.confirmed,true);
      events.push(`agent-${error.code}`);
      return {ok:true,value:'restored'};
    }};
  const runtime=faultRuntime({recovery:()=>recovery,context:()=>({phase:'assertion',intent:'observe'}),
    request:async(method,path)=>{assert.equal(method,'GET');assert.equal(path,'/source');events.push('read');return values.shift();}});
  return {events,run:()=>poll(runtime.request)(()=>runtime.request('GET','/source'),'查找当前目标',18000,
    {assertion:true,target:{surface:'native',text:'目标'}})};
}

test('viewport search is part of a single check and can satisfy the original predicate',async()=>{
  const f=fixture({values:[false,'visible'],scroll:true});
  assert.equal(await f.run(),'visible');assert.deepEqual(f.events,['read','scroll-1','read']);
});
test('a notice is expected, and both checks are available after dismissal',async()=>{
  const f=fixture({values:[false,false,'ready'],notice:true});
  assert.equal(await f.run(),'ready');assert.deepEqual(f.events,['read','dismiss','read','read']);
});
test('a persistent failure after dismissal triggers exactly one resumable handoff',async()=>{
  const f=fixture({values:[false,false,false],notice:true});
  assert.equal(await f.run(),'restored');assert.deepEqual(f.events,['read','dismiss','read','read','agent-ERR_ASSERTION']);
});
test('both rounds can scroll and only two unsuccessful rounds trigger intervention',async()=>{
  const f=fixture({values:[false,false,false,false],scroll:true});
  assert.equal(await f.run(),'restored');assert.deepEqual(f.events,['read','scroll-1','read','read','scroll-2','read','agent-ERR_ASSERTION']);
});
test('successful first read never scrolls or invokes recovery',async()=>{
  const f=fixture({values:['ready'],scroll:true});assert.equal(await f.run(),'ready');assert.deepEqual(f.events,['read']);
});
