import {deviceTools} from '../ios-mcp-device.mjs';
import {digest,safeScreen} from './device.mjs';
import {actionPolicy} from './action-policy.mjs';
import {canResume} from './execution-context.mjs';

// Only reversible viewport changes and dismissals. Business effects and their
// postconditions are owned by registered case tools, never model parameters.
export function planningDevice({device,lease,context,enabled}) {
  async function read(){
    if(!enabled() || device.uncertain() || !canResume(context()))return;
    const surface=device.context()||'NATIVE_APP';
    const api=(device.tools??deviceTools)({session:device.session(),folder:device.folder,agentOnly:true,
      initialContext:surface,onTimeout:device.timeout});
    const native=await api.invoke('get_native_elements');
    if(native.blocked || safeScreen(native,'navigation').summary.kind==='protected')return;
    const view=surface==='NATIVE_APP'?native:await api.invoke('get_web_elements');
    const {summary}=safeScreen(view,'navigation');
    if(view.blocked || ['protected','loading'].includes(summary.kind))return;
    const controls=view.elements.filter(e=>e.clickable && actionPolicy(e).level===1);
    const buttons=controls.filter(e=>/^(关闭|稍后再说|跳过|我知道了|知道了)$/.test(e.label) &&
      (e.dialog || summary.kind==='intro') && controls.filter(c=>c.label===e.label).length===1);
    const actions=buttons.map((_,i)=>`dismiss:${i}`);
    if(summary.kind==='navigation' && (view.scrollable || surface!=='NATIVE_APP'))actions.push('scroll:down','scroll:up');
    const signature=digest([surface,view.page,view.elements.map(e=>[e.role,e.label,e.x,e.y,e.clickable,e.dialog])]);
    return {api,buttons,signature,actions,summary:{surface:summary.surface,page:summary.page,kind:summary.kind,
      controls:controls.length,dismissals:buttons.map(e=>e.label)}};
  }
  return {
    inspect:()=>lease.borrow(async()=>{
      const frame=await read();
      if(frame)return {actions:frame.actions,signature:frame.signature,summary:frame.summary};
    }),
    operate:(action,signature)=>lease.borrow(async()=>{
      const frame=await read();
      if(!frame || signature!==frame.signature || !frame.actions.includes(action))return false;
      const [op,arg]=action.split(':');
      if(op==='dismiss')await frame.api.invoke('click_element',{id:frame.buttons[Number(arg)].id});
      else await frame.api.invoke('scroll_page',{direction:arg});
      return true;
    }),
  };
}
