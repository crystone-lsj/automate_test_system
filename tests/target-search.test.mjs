import test from 'node:test';
import assert from 'node:assert/strict';
import {searchTarget} from '../agent/target-search.mjs';
import {webTarget} from '../ios-mcp-device.mjs';
import vm from 'node:vm';

function setup(web=true){
  const f={moves:[],index:0,web,blocked:false,visibleAt:2};
  const target={text:'微信支付',surface:web?'web':'native'};
  const tools=()=>({
    async invoke(name,args){
      if(name==='get_native_elements')return {surface:'NATIVE_APP',elements:[{role:'Button',label:`选项${f.index}`}],blocked:f.blocked,scrollable:true};
      assert.equal(name,'scroll_page');assert.ok(!web);f.moves.push(args.direction);f.index++;
    },
    async inspectTarget(_,direction){
      assert.ok(web);
      if(direction){f.moves.push(direction);f.index++;return {};}
      return {page:'/order',position:f.stuck?0:f.index,atTop:f.index===0,atBottom:f.index===4,scrollable:true,...f.state};
    },
  });
  const device={session:()=>1,context:()=>web?'WEBVIEW_1':'NATIVE_APP',uncertain:()=>false,tools};
  f.run=()=>searchTarget({device,target,check:async()=>({ok:f.index===f.visibleAt,value:`fresh-${f.index}`}),log(){},settle:async()=>{}});
  return f;
}
for(const web of [true,false])test(`${web?'H5':'Native'} checks before each scroll and returns a fresh match`,async()=>{
  const f=setup(web);f.visibleAt=0;assert.equal((await f.run()).result.value,'fresh-0');assert.deepEqual(f.moves,[]);
  f.visibleAt=2;assert.equal((await f.run()).result.value,'fresh-2');assert.deepEqual(f.moves,['down','down']);
});
test('blocked surface, disabled control and stuck scroll do not produce a false match',async()=>{
  const f=setup();f.blocked=true;assert.ok(!(await f.run()).result);assert.deepEqual(f.moves,[]);
  f.blocked=false;f.state={disabled:true};assert.match((await f.run()).trace.status,/不可用/);assert.deepEqual(f.moves,[]);
  f.state={};f.stuck=true;f.visibleAt=-1;assert.match((await f.run()).trace.status,/无进展/);assert.equal(f.moves.length,2);
});
test('H5 checks full DOM, centers offscreen exact label and refuses an obscured hit',()=>{
  let y=920,blocked=false;
  const node={textContent:'微信支付',getClientRects:()=>[1],getBoundingClientRect:()=>({left:0,top:y,width:80,height:30}),
    contains:e=>e===node,closest:()=>null,scrollIntoView:()=>{y=200;}};
  const document={scrollingElement:{clientHeight:600,scrollHeight:1200,scrollTop:0},querySelectorAll:s=>s==='strong'?[node]:[],elementFromPoint:()=>blocked?{}:node};
  const inspect=vm.runInNewContext(`(${webTarget})`,{location:{pathname:'/order',hash:''},document,innerWidth:500,innerHeight:600,getComputedStyle:()=>({})});
  const target={selector:'strong',text:'微信支付'};
  assert.equal(inspect(target).visible,false);assert.equal(inspect(target).found,true);
  inspect(target,'down','/order');assert.ok(inspect(target).visible);
  blocked=true;assert.equal(inspect(target).visible,false);
});
