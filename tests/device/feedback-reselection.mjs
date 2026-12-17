// Local MCP + Appium, synthetic H5 data. The only click target is inside the temporary root.
import {prepare} from '../sdk-lab/ipad.mjs';
import assert from 'node:assert/strict';
import {mkdir,mkdtemp,writeFile} from 'node:fs/promises';
import {resolve,join} from 'node:path';
import {createCourseSelection} from '../../学什么测试用例仓库/pages/course-selection.mjs';
import {executionContext} from '../../agent/execution-context.mjs';
import {exclusiveDevice} from '../../agent/device.mjs';
import {faultRuntime} from '../../agent/fault-runtime.mjs';
import {runnerRecovery} from '../../agent/runner-recovery.mjs';
import {createPageTiming} from '../../ios-page-timing.mjs';
const folder=await mkdtemp(resolve('reports/feedback-reselection-'));
console.log(folder);
const config={};
const app=await prepare({folder,heading:'选课反馈',labels:[],target:'',complete:'',onStage:console.log,navigationLab:true});
const reports=[];
try{
  for(const offline of [false,true]){
    await app.js(`const root=document.getElementById(arguments[0]);root.dataset.steps='';
      root.style.cssText='position:fixed;inset:0;z-index:2147483647;background:white;padding:8%;color:#123';
      root.addEventListener('click',e=>e.stopPropagation());
      const el=(parent,tag,cls,text,click)=>{const b=document.createElement(tag);b.className=cls;b.textContent=text;
        if(click){b.type='button';b.onclick=e=>{e.preventDefault();e.stopPropagation();root.dataset.steps+=text+'|';click()};}
        parent.append(b);return b;};
      function list(){root.replaceChildren();for(let i=1;i<=4;i++){
        const a=el(root,'article','course-card','');el(a,'button','course-card__title','课程'+i,()=>detail(i));
        a.onclick=()=>detail(i);}}
      function detail(i){root.replaceChildren();const d=el(root,'div','h5-class-detail-page','');
        el(el(d,'div','app-nav-bar',''),'button','back-btn','返回',list);el(d,'h1','summary-title','课程'+i);el(d,'span','summary-code','course-'+i);
        const footer=el(d,'div','class-detail-footer','');const b=el(footer,'button','',i<3?'诊断后添加':'添加选课单',()=>{
          if(i===4){b.textContent='已添加选课单';el(footer,'span','footer-tool__cart-count','1');return;}
          const dialog=el(d,'div','bx-confirm-dialog','');dialog.setAttribute('role','dialog');
          el(dialog,'h2','',i<3?'请先参加入学诊断':'您已成功报名过该班，无需重复报名');
          el(dialog,'button','',i<3?'取消':'知道了',()=>dialog.remove());});}
      list();`);
    const lease=exclusiveDevice(),timing=createPageTiming(),execution=executionContext('lab');execution.reset('cart');
    const device={session:()=>app.session,context:()=>app.webview,uncertain:()=>false};
    const recovery=runnerRecovery({caseRepo:folder,id:'cart',suite:'lab',config:{...config,mode:'sdk'},offline,device,timing,lease,discoverOnSuccess:false,
      info:()=>({build:'lab',activeStep:'select-course'}),accountScope:()=> 'isolated'});
    const request=async(method,path,body)=>{
      lease.assertOwner();
      if(path==='/context')return;
      if(path==='/contexts')return [app.webview];
      if(path==='/execute/sync')return app.js(`const root=document.getElementById(arguments[0]);
        const scoped={visibilityState:'visible',elementFromPoint:document.elementFromPoint.bind(document),querySelector:root.querySelector.bind(root),querySelectorAll:root.querySelectorAll.bind(root)};
        return (function(document){return (function(){${body.script}}).apply(null,Array.from(arguments).slice(1));})(scoped,...Array.from(arguments).slice(1));`,...body.args);
      if(path.endsWith('/click')){
        const target=path.split('/')[2];
        const clicked=await app.js(`const root=document.getElementById(arguments[0]), el=arguments[1];if(!el || !root.contains(el))return false;el.click();return true;`,{'element-6066-11e4-a52e-4f735466cecf':target});
        assert.ok(clicked);return;
      }
      throw Error('unexpected request');
    };
    const runtime=faultRuntime({request,once:execution.once,resolveWrite:execution.resolveWrite,recovery:()=>recovery,context:execution.current});
    const page=createCourseSelection({request:runtime.request,now:timing.now,setStage:console.log,beginPage:execution.begin});
    try{assert.equal(await page.addCourseFromList(),'课程4');}
    finally{
      const summary=await recovery.finish();reports.push({offline,summary,operations:execution.operations()});
      await writeFile(join(folder,'result.json'),JSON.stringify({device:'iPad',model:'none',fixture:'isolated',reports},null,2));
    }
    assert.deepEqual(execution.operations().map(e=>e.outcome),['rejected','confirmed']);
    const steps=await app.js('return document.getElementById(arguments[0]).dataset.steps');
    assert.equal(steps,'诊断后添加|取消|返回|诊断后添加|取消|返回|添加选课单|知道了|返回|添加选课单|');
    assert.equal(reports.at(-1).summary.calls,0);
    console.log('通过',offline?'离线条件回放':'本地预期交互及换课');
  }
}finally{await app.close();}
