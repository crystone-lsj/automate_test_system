import { setTimeout as delay } from 'node:timers/promises';
import { digest, safeScreen } from './device.mjs';
import { deviceTools } from '../ios-mcp-device.mjs';

// Search only moves the viewport. Each success is a fresh result from the script's
// predicate. Never return an MCP handle or a previous WebDriver element.
export async function searchTarget({device,target,check,log=console.log,settle=()=>delay(350),maxMoves=8,ms=28000,round}) {
  const initial=device.context()||'NATIVE_APP';
  const end=Date.now()+ms;
  const api=(device.tools??deviceTools)({session:device.session(),folder:device.folder,initialContext:initial,
    agentOnly:true,remaining:()=>end-Date.now(),onTimeout:device.timeout});
  const name=/^(微信支付|支付宝支付)$/.test(target.text)?target.text:'目标控件';
  const trace={target:name,round,actions:[],status:'未确认'};
  const finish=(status,result)=>{
    trace.status=status;
    log(`[定位接管] ${name} · ${status} · 滚动 ${trace.actions.length} 次`);
    return {trace,result};
  };
  let previous,stuck=0,direction='down',root,initialTop,missing=0;
  const active=()=>!device.uncertain() && (device.context()||'NATIVE_APP')===initial && Date.now()<end-300;
  try {
    while(active()) {
      const native=await api.invoke('get_native_elements');
      if(native.blocked || safeScreen(native,'navigation').summary.kind==='protected')return finish('原生弹窗或受保护页面，停止滚动');
      const web=initial.startsWith('WEBVIEW');
      if(!web && native.hasWebView && target.surface!=='native')return finish('检测到嵌入的 H5，当前上下文未确认');
      if((web?'web':'native')!==target.surface)return finish('页面与目标上下文不符');
      const state=web?await api.inspectTarget(target):{
        page:'native',position:digest(native.elements.map(e=>[e.role,e.label,e.x,e.y])),
        found:native.elements.some(e=>e.label===target.text),scrollable:native.scrollable,
      };
      if(!state || state.blocked || !active())return finish('页面不可用或被遮挡');
      if(!trace.surface){
        trace.surface=web?'H5':'原生';root=state.page;initialTop=state.atTop;
        log(`[页面识别] ${trace.surface} · 查找${name}`);
      }
      if(root!==state.page)return finish('页面已切换，停止滚动');
      // The caller already inspected this viewport for this round.
      const hit=round && !trace.actions.length?undefined:await check();
      if(hit?.ok)return finish('原定位复核通过',hit);
      if(!active())break;
      if(state.disabled)return finish('目标已渲染但不可用');
      if(state.ambiguous)return finish('匹配到多个目标');
      if(state.found && !web)return finish('原生控件存在，原定位未通过');
      if(state.found && state.visible)return finish('已显示，原定位未通过');
      if(state.found && state.hidden)return finish('目标存在但被隐藏');
      if(state.position===previous)stuck++;else stuck=0;
      if(state.found && state.direction)direction=state.direction;
      if(!state.found && (state.scrollable===false || web && (direction==='down'?state.atBottom:state.atTop))) {
        if(web && state.scrollable && direction==='down' && !initialTop){direction='up';stuck=0;}
        else if(!round && ++missing<2){await settle();continue;}
        else return finish(web?'已检查当前 DOM 和滚动范围，未匹配目标':'未找到可滚动的原生列表');
      } else missing=0;
      if(stuck>=2){
        if(!web && direction==='down'){direction='up';stuck=0;}
        else return finish(state.found?'目标在屏外或被遮挡，滚动无进展':'滚动无进展，无法确认目标');
      }
      if(trace.actions.length>=maxMoves)break;
      previous=state.position;
      const movement=web?await api.inspectTarget(target,direction,root):await api.invoke('scroll_page',{direction});
      if(movement?.blocked)return finish('页面发生变化，停止滚动');
      trace.actions.push({action:'scroll_page',direction});
      log(`[定位接管] ${trace.surface} · 向${direction==='down'?'下':'上'}滚动，重新定位${name}`);
      await settle();
    }
    return finish('达到搜索上限，无法确认目标');
  } catch(error) {
    if(error.code==='ERR_ASSERTION')throw error;
    return finish('设备或上下文不可用，未确认目标');
  }
}
