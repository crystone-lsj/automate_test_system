import test from 'node:test';
import assert from 'node:assert/strict';
import { spawn } from 'node:child_process';
import { createInterface } from 'node:readline';
import { deviceChannel,deviceDefinitions } from '../agent/sdk-device.mjs';
import { sdkSession } from '../agent/provider.mjs';
const screen=(id='element',label='山岚')=>({surface:'NATIVE_APP',total:1,elements:[{id,role:'Button',label,clickable:true,x:10,y:20,width:40,height:30}]});

test('generic session exposes 13 device tools while the host owns lifecycle and replay',()=>{
  const names=deviceDefinitions.map(t=>t.name);
  assert.equal(new Set(names).size,13);
  for(const name of ['get_webviews','get_native_elements','get_web_elements','input_text','click_element','verify_step','get_screenshot','scroll_page','go_back','switch_context']) assert.ok(names.includes(name));
  for(const name of ['start_test_session','end_test_session','launch_app','attach_test_session','replay_segment'])assert.ok(!names.includes(name));
});
test('fresh arbitrary IDs are accepted once, stale and sensitive clicks are rejected',async()=>{
  let i=0,clicks=0;
  const api=deviceChannel({invoke:async name=>{
    if(name==='get_native_elements')return screen(`id${++i}`,i===3?'确认付款':'夏至-'+i);
    clicks++;return {};
  }});
  const tap=id=>api.call('click_element',{id});
  assert.ok((await tap('id1')).error);
  await api.call('get_native_elements');await api.call('get_native_elements');
  assert.ok((await tap('id1')).error);assert.ok((await tap('id2')).executed);
  assert.ok((await tap('id2')).error);await api.call('get_native_elements');
  assert.ok((await tap('id3')).error);assert.equal(clicks,1);
  assert.doesNotMatch(JSON.stringify(api.events),/夏至|确认付款|id2/);
});
test('reject invalid arguments, unobserved WebViews, protected snapshots and account input',async()=>{
  const api=deviceChannel({invoke:async name=>name==='get_webviews'?{webviews:[{id:'v1',url:'https://example.org/list?password=private',title:'Lab'}]}:name==='get_web_elements'?{...screen(),blocked:true}:{context:'v1'}});
  assert.ok((await api.call('switch_context',{id:'v1'})).error);
  assert.doesNotMatch(JSON.stringify(await api.call('get_webviews')),/private/);
  assert.equal((await api.call('switch_context',{id:'v1'})).context,'v1');
  assert.ok((await api.call('get_web_elements')).error);
  assert.ok((await api.call('input_text',{id:'element',text:'密码'})).error);
  assert.ok((await api.call('scroll_page',{direction:'right'})).error);
  assert.ok((await api.call('launch_app',{restart:true})).error);
});
test('a failed device write stops all following operations and cancellation blocks new commands',async()=>{
  let count=0;
  const api=deviceChannel({invoke:async name=>{count++;if(name==='get_native_elements')return screen();throw Error('sensitive error');}});
  assert.ok((await api.call('get_native_elements',{},AbortSignal.abort())).error);
  await api.call('get_native_elements');
  assert.match((await api.call('click_element',{id:'element'})).error,/不确定/);
  assert.ok((await api.call('get_native_elements')).error);assert.equal(count,2);
});
test('screenshot tool produces a synthetic layout only, without reading original image pixels',async()=>{
  const calls=[];
  const api=deviceChannel({invoke:async name=>{calls.push(name);return screen('id','private-label');}});
  const {content}=await api.call('get_screenshot');
  const image=Buffer.from(content[0].data,'base64');assert.equal(image.readUInt32BE(),0x89504e47);
  assert.deepEqual(calls,['get_native_elements']);assert.ok(!image.includes('private-label'));
});
test('SDK uses the actual stdio MCP subprocess and host assertion overrides model claim',async()=>{
  const channel=deviceChannel({invoke:async()=>screen()});
  class FakeSDK {
    constructor(options){this.options=options;}
    startThread(){return {run:async()=>{
      const {command,args}=this.options.config.mcp_servers.ios_device;
      const child=spawn(command,args,{stdio:['pipe','pipe','ignore']});
      const lines=createInterface({input:child.stdout})[Symbol.asyncIterator]();let id=0;
      async function rpc(method,params){child.stdin.write(JSON.stringify({jsonrpc:'2.0',id:++id,method,params})+'\n');return JSON.parse((await lines.next()).value).result;}
      try {
        assert.equal((await rpc('tools/list')).tools.length,13);
        const read=await rpc('tools/call',{name:'get_native_elements',arguments:{}});
        assert.equal(JSON.parse(read.content[0].text).elements[0].label,'山岚');
        return {finalResponse:'PASSED',usage:{input_tokens:5,output_tokens:4}};
      } finally {child.stdin.end();}
    }};}
  }
  const session=await sdkSession({Codex:FakeSDK,key:'mock',model:'test',baseUrl:'https://example.invalid/v1',device:channel});
  try {
    const result=await session.run({goal:'演示',verify:async()=>false});assert.equal(result.verified,false);
    assert.equal(result.tokens,9);assert.equal(result.events.length,1);
    await assert.rejects(session.run({goal:'演示',verify:async()=>true,signal:AbortSignal.abort()}),{name:'AbortError'});
  } finally {await session.close();}
  assert.ok((await channel.call('get_native_elements')).error);
});
