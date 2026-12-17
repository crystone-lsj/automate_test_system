import {informational} from './operation-feedback.mjs';
import {nativeElements,deviceTools} from '../ios-mcp-device.mjs';
import {withFrame,applyVisual} from './visual-frame.mjs';
import {digest} from './device.mjs';
import {setTimeout as delay} from 'node:timers/promises';

// Only a verified single informational dismissal can be tapped in assertion mode.
// Each capture is scoped to the original foreground app and the current step.
const directions=['up','down','left','right'];
const scrollActions=directions.map(direction=>`scroll-${direction}`);
const token=ctx=>digest([ctx.suiteId,ctx.caseId,ctx.stepId,ctx.pageId,ctx.phase,ctx.intent]);

// Use the actual WebView viewport on mixed pages. The device rechecks the
// scroll container and bounds before dispatch. No coordinate input from the model.
function region(frame){
  if(frame.web?.modal)return;
  if(frame.web){
    const [x,y,w,h]=frame.frame;
    const box=[(x+.2*w)/frame.width,(y+.2*h)/frame.height,.6*w/frame.width,.6*h/frame.height]
      .map(n=>Math.round(1000*n));
    if(box[0]<0 || box[1]<0 || box[2]<40 || box[3]<40 || box[0]+box[2]>1000 || box[1]+box[3]>1000)return;
    return box.join(':');
  }
  if(/<XCUIElementType(?:Table|CollectionView|ScrollView)\b[^>]*visible="true"/.test(frame.tree))return '180:250:540:610';
}
function dismissible(frame){
  const row=frame.web?.rows[0];
  if(!frame.web?.notice || !frame.web.modal || frame.web.rows.length!==1 || !row.dialog || !row.clickable)return false;
  return informational({message:frame.web.notice,label:row.label,count:1}) && frame.rows.length===1 && frame.rows[0].effect==='dismiss';
}
export function assertionDevice({device,lease,context,enabled,render,allowedPage=()=>true,scanning=false}){
  const start=token(context());
  const allowed=()=>enabled() && !device.uncertain() && token(context())===start &&
    !['startup','manual','handoff','submission'].includes(context().phase) &&
    !['manual','payment','submit','write'].includes(context().intent);
  let offered,origin,dismissed=false;
  async function access(fn){
    if(!allowed())return;
    return lease.borrow(async()=>{
      const initial=device.context()||'NATIVE_APP';
      const api=(device.tools??deviceTools)({session:device.session(),initialContext:initial,agentOnly:true,folder:device.folder,onTimeout:device.timeout});
      try{
        return await withFrame(api,initial,[],async frame=>{
          if(!allowed() || frame.loading || !allowedPage(frame.tree,frame.surface))return;
          origin??=frame.page;
          if(frame.page!==origin)return;
          const nativeText=frame.web?[]:nativeElements(frame.tree)
            .filter(el=>el.role==='StaticText' && !el.label.includes('后取消'))
            .map(el=>[el.label,el.x,el.y,el.width,el.height]);
          const fingerprint=digest([frame.state,frame.page,frame.web?.key,nativeText]);
          return fn(api,{...frame,state:fingerprint});
        });
      }catch(error){if(error.code==='RESTORE_FAILED')device.timeout();throw error;}
    });
  }
  return {
    capture:()=>{
      offered=undefined;
      return access(async(api,frame)=>{
        const {tree,width,height,mask,state,surface,page}=frame;
        let image,lines=[];
        if(render){
          const pixels=await api.visual('image');
          const result=await render(pixels,{aspect:width/height,mask,assertion:true}).catch(()=>({}));
          if(result.blocked)return;
          image=result.image;lines=result.lines??[];
        }
        if(!allowed())return;
        const scrollable=!!region(frame);
        const canDismiss=!dismissed && dismissible(frame);
        if(scrollable || canDismiss)offered=state;
        const controls=frame.controls.map(({source,role,label,selected})=>({source,role,label,selected}));
        return {tree,lines,image,state,...(scanning?{width,height,web:frame.web}:{}),scrollable,canDismiss,modal:!!frame.web?.modal,surface,page,controls};
      });
    },
    dismiss:async state=>{
      if(!state || state!==offered || dismissed)return false;
      offered=undefined;
      const ok=await access(async(api,frame)=>{
        if(!allowed() || state!==frame.state || !dismissible(frame))return false;
        dismissed=true;
        return applyVisual(api,frame,'tap:0');
      });
      if(ok)await delay(450);
      return !!ok;
    },
    scroll:async(state,direction='down')=>{
      if(!state || offered!==state || !directions.includes(direction))return false;
      offered=undefined;
      const ok=await access(async(api,frame)=>{
        const box=scanning && !frame.web && region(frame)?'180:310:540:420':region(frame);
        if(!box || frame.state!==state || !allowed()){console.log('[断言复核] 页面或滚动区域已变化');return false;}
        return applyVisual(api,frame,`swipe:${direction}:${box}`);
      });
      if(ok)await delay(650);
      return !!ok;
    }
  };
}

export async function reviewAssertion({device,assess,decide,query,record,recheck,log=console.log}){
  const references=await query();
  let scrolled=false,previous,rescanned=false;
  for(let pass=0;pass<3;pass++){
    const frame=await device.capture();
    if(!frame)return false;
    const {summary,proof}=assess({...frame,scrolled,correlated:references.orderInList==='matched'});
    const evidence={...summary,visual:!!frame.image,ocrLines:frame.lines.length};
    record.frames.push(evidence);
    if(proof){record.result='verified';return true;}
    if(pass===2 || scrolled && previous===frame.state)break;
    const actions=['finish-review','read-again'];
    if(recheck && !rescanned)actions.push('scan-full-list');
    if(frame.scrollable)actions.push(...scrollActions);
    const choice=await decide({actions,evidence,references,image:frame.image,screen:{surface:frame.surface,page:frame.page,controls:frame.controls}});
    if(choice.startsWith('classify:'))record.classification=choice.slice(9);
    const rescan=actions.includes('scan-full-list') && ['scan-full-list','classify:LOCATOR_ERROR','classify:INSUFFICIENT_EVIDENCE'].includes(choice);
    if(rescan){
      rescanned=true;scrolled=true;
      record.decisions.push('scan-full-list');
      log('[断言复核] 重新查找新增订单，匹配后立即结束');
      const result=await recheck();
      record.recheck=result;
      if(result.status==='PASS'){record.result='verified';return true;}
      continue;
    }
    record.decisions.push(choice.startsWith('classify:')?'finish-review':actions.includes(choice)?choice:'blocked');
    if(!actions.includes(choice) || choice==='finish-review')break;
    if(scrollActions.includes(choice)){
      if(!await device.scroll(frame.state,choice.slice(7)))break;
      scrolled=true;previous=frame.state;
      log(`[断言复核] ${frame.surface??'页面'} · ${choice} · 重新取证`);
    }
  }
  return false;
}

// A terminal assertion has no resumable continuation. Collect evidence only,
// retaining the original result even when another viewport explains the failure.
export async function inspectFailure({device,decide,record,failure,log=console.log}){
  const seen=new Set();
  let last;
  for(let i=0;i<3;i++){
    const frame=await device.capture();
    if(!frame)break;
    const {surface,page,controls}=frame;
    last={image:frame.image,summary:{surface,page,controls}};
    const evidence={surface,page,visual:!!frame.image,ocrLines:frame.lines.length,controls:controls.length};
    record.frames.push(evidence);
    if((!frame.scrollable && !frame.canDismiss) || seen.has(frame.state) || i===2)break;
    seen.add(frame.state);
    const actions=frame.canDismiss?['dismiss-notice','read-again']:[...scrollActions,'read-again'];
    const choice=await decide({actions,evidence:{...evidence,failure,previous:record.decisions.slice()},image:frame.image,screen:last.summary});
    if(choice.startsWith('classify:'))return {classification:choice.slice(9),screen:last};
    if(!actions.includes(choice))break;
    record.decisions.push(choice);
    if(choice==='read-again'){seen.delete(frame.state);continue;}
    if(choice==='dismiss-notice'){
      if(!await device.dismiss(frame.state))break;
      log('[断言复核] 已关闭单按钮信息提示，重新核对现场');continue;
    }
    if(!await device.scroll(frame.state,choice.slice(7)))break;
    log(`[断言复核] ${surface} · ${choice} · 重新取证`);
  }
  return {screen:last};
}
