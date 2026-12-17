import {stableRead} from './page-stability.mjs';
import {deviceTools} from '../ios-mcp-device.mjs';
import {canResume} from './execution-context.mjs';
import {withFrame,applyVisual} from './visual-frame.mjs';
import {visualCommand} from './visual-actions.mjs';
import {setTimeout as delay} from 'node:timers/promises';

const screenState=frame=>frame?.summary?.state??frame?.summary?.page;

export async function waitForStableFrame(inspect, { previous, allowSame=false, expected, requireBack=false, visual=false,
  timeout=15_000, interval=500, clock=()=>performance.now(), sleep=delay }={}) {
  try{
    const eligible=frame=>{
      const state=screenState(frame);
      return state && !frame.summary.loading && (allowSame || state!==screenState(previous)) &&
        (!expected || state===expected) && (!requireBack || frame.actions.includes('back'))?state:undefined;
    };
    let candidate;
    return await stableRead(async()=>{
      const probe=await inspect(null,{structureOnly:true});
      const key=eligible(probe);
      if(visual && key && key===candidate){
        const current=await inspect();
        if(eligible(current)===key)return current;
        candidate=undefined;return;
      }
      candidate=key;
      return probe;
    },{surface:'视觉',timeout,interval,clock,sleep,key:eligible});
  }catch(error){if(error.code!=='UI_UNSTABLE')throw error;}

}

export function planningDevice({device,lease,context,enabled,render,log=console.log}) {
  let offered;
  // An assertion without an explicit operation scope grants evidence access only.
  const allowed=()=>enabled()&&!device.uncertain()&&canResume(context()) &&
    (context().phase!=='assertion'||!!context().intent);
  const readable=()=>enabled()&&!device.uncertain()&&context().phase==='assertion' && !['manual','submit','payment'].includes(context().intent);
  async function access(run,permission=allowed){
    if(!permission())return;
    const initial=device.context()||'NATIVE_APP';
    const api=(device.tools??deviceTools)({session:device.session(),folder:device.folder,agentOnly:true,
      initialContext:initial,onTimeout:device.timeout});
    try{return await withFrame(api,initial,context().choices??[],frame=>run(api,frame));}
    catch(error){if(error.code==='RESTORE_FAILED')device.timeout();throw error;}
  }
  async function inspect(crop=null,{structureOnly=false,assertion=false}={}){
    offered=undefined;
    const permission=assertion?readable:allowed;
    if(!permission())return;
    try{return await lease.borrow(()=>access(async(api,frame)=>{
      const {signature,surface,width,height,controls,page}=frame;
      let image,ocrLines;
      if(render && !structureOnly){
        try{
          const pixels=await api.visual('image');
          const output=await render(pixels,{crop,aspect:width/height,mask:frame.mask,assertion});
          ocrLines=output.lines?.length;
          if(output.blocked)return;
          image=output.image;
        }catch {log('[视觉] 无法完成截图脱敏，仅使用控件结构');}
      }
      if(!permission())return;
      if(assertion)return {image,summary:{surface,page,ocrLines,loading:frame.loading,
        controls:controls.map(({role,source,label,selected})=>({role,source,label,selected}))}};
      const actions=controls.filter(c=>c.allowed).map(c=>`tap:${c.id}`);
      const backs=controls.filter(c=>c.allowed==='back');
      if(backs.length===1)actions.push('back');
      const scroll=!frame.web?.modal && (!!frame.web || /<XCUIElementType(?:ScrollView|Table|CollectionView)\b[^>]*visible="true"/.test(frame.tree));
      if(scroll)for(const d of ['up','down','left','right'])actions.push(`scroll:${d}`);
      const capabilities=image?['crop','point']:[];
      if(scroll)capabilities.push('swipe');
      offered={signature,actions,capabilities,back:backs[0]?.id};
      log(`[视觉] ${surface} · ${image?(crop?'局部截图':'完整截图'):'结构观察'} · ${controls.length} 个控件`);
      return {signature,actions,image,summary:{surface,page,state:frame.state,loading:frame.loading,controls,capabilities,crop:image?crop:null}};
    },permission));}catch(error){
      if(device.uncertain()||error.code==='RESTORE_FAILED')throw error;
      log('[视觉] 当前页面或上下文未确认，不提供视觉动作');
    }
  }
  async function operate(action,signature){
    const frame=offered;offered=undefined;
    const command=visualCommand(action);
    if(!frame || !allowed() || signature!==frame.signature ||
       !(frame.actions.includes(action)||frame.capabilities.includes(command?.op)) || command?.op==='crop')return false;
    const result=await lease.borrow(()=>access(async(api,latest)=>{
      if(!allowed() || latest.loading || signature!==latest.signature){log('[视觉] 宿主拒绝过期页面');return false;}
      let resolved=action;
      if(action==='back')resolved=`tap:${frame.back}`;
      if(action.startsWith('scroll:'))resolved=`swipe:${action.slice(7)}:150:155:700:690`;
      return applyVisual(api,latest,resolved);
    }));
    if(result)await delay(350);
    log(`[视觉] ${action} · ${result?'已执行，重新观察':'页面已变或目标不可操作'}`);
    return Boolean(result);
  }
  return {inspect,operate,inspectStable:options=>waitForStableFrame(inspect,options),autoObserve:!!render};
}
