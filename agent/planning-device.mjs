import {deviceTools} from '../ios-mcp-device.mjs';
import {canResume} from './execution-context.mjs';
import {withFrame,applyVisual} from './visual-frame.mjs';
import {visualCommand} from './visual-actions.mjs';
import {setTimeout as delay} from 'node:timers/promises';

export function planningDevice({device,lease,context,enabled,render,log=console.log}) {
  let offered;
  const allowed=()=>enabled()&&!device.uncertain()&&canResume(context());
  async function access(run){
    if(!allowed())return;
    const initial=device.context()||'NATIVE_APP';
    const api=(device.tools??deviceTools)({session:device.session(),folder:device.folder,agentOnly:true,
      initialContext:initial,onTimeout:device.timeout});
    try{return await withFrame(api,initial,context().choices??[],frame=>run(api,frame));}
    catch(error){if(error.code==='RESTORE_FAILED')device.timeout();throw error;}
  }
  async function inspect(crop=null){
    offered=undefined;
    if(!allowed())return;
    try{return await lease.borrow(()=>access(async(api,frame)=>{
      const {signature,surface,width,height,controls,page}=frame;
      let image;
      if(render){
        try{
          const pixels=await api.visual('image');
          const output=await render(pixels,{crop,aspect:width/height,mask:frame.mask});
          if(output.blocked)return;
          image=output.image;
        }catch {log('[视觉] 无法完成截图脱敏，仅使用控件结构');}
      }
      if(!allowed())return;
      const actions=controls.filter(c=>c.allowed).map(c=>`tap:${c.id}`);
      const backs=controls.filter(c=>c.allowed==='back');
      if(backs.length===1)actions.push('back');
      const scroll=!frame.web?.modal && (!!frame.web || /<XCUIElementType(?:ScrollView|Table|CollectionView)\b[^>]*visible="true"/.test(frame.tree));
      if(scroll)for(const d of ['up','down','left','right'])actions.push(`scroll:${d}`);
      const capabilities=image?['crop','point']:[];
      if(scroll)capabilities.push('swipe');
      offered={signature,actions,capabilities,back:backs[0]?.id};
      log(`[视觉] ${surface} · ${image?(crop?'局部截图':'完整截图'):'结构观察'} · ${controls.length} 个控件`);
      return {signature,actions,image,summary:{surface,page,controls,capabilities,crop:image?crop:null}};
    }));}catch(error){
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
      if(!allowed() || signature!==latest.signature){log('[视觉] 宿主拒绝过期页面');return false;}
      let resolved=action;
      if(action==='back')resolved=`tap:${frame.back}`;
      if(action.startsWith('scroll:'))resolved=`swipe:${action.slice(7)}:150:155:700:690`;
      return applyVisual(api,latest,resolved);
    }));
    if(result)await delay(350);
    log(`[视觉] ${action} · ${result?'已执行，重新观察':'页面已变或目标不可操作'}`);
    return Boolean(result);
  }
  return {inspect,operate,autoObserve:!!render};
}
