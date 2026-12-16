import { setTimeout as delay } from 'node:timers/promises';
import { deviceTools } from '../ios-mcp-device.mjs';
import { deviceChannel, sensitive } from './sdk-device.mjs';
import { digest, safeScreen } from './device.mjs';

const native = 'NATIVE_APP';
const reads = new Set(['get_native_elements','get_web_elements']);
const mutations = new Set(['click_element','input_text','scroll_page','go_back','get_playback_progress']);
const protectedText = /相机|拍照|上传照片|重拍|提交作业|作业提交|付款码|收货地址|选择学生|切换学生|密码|验证码|登录|隐私协议|授权|支付|付款|绑定手机|正在上传|正在批改|判题中|确认提交|未能识别到题目|选择学员|切换学员|password|sign in|checkout/i;
const key = el => digest([el.role,el.label,el.context,!!el.dialog]);
const hash = value => typeof value==='string' && /^[a-f0-9]{24}$/.test(value);
const replayable = s => s && hash(s.before) && hash(s.after) && s.before!==s.after && ['web','native'].includes(s.surface) &&
  (s.action==='click_element' && hash(s.target) || s.action==='scroll_page' && ['down','up'].includes(s.direction) || s.action==='go_back');
const goals = {
  'clear-overlay':'Dismiss only the obstructing informational overlay. Stop immediately when the dialog is gone. Do not click the underlying navigation target.',
  learning:'Restore the 学习 page.', courses:'Restore the 全部课程 page.', profile:'Restore the 我的 page without changing accounts.',
  'find-list-item':'Reveal the obstructed course list. Do not choose a course or lesson.',
  navigation:'Remove a reversible obstruction from the current page. Do not guess the next business action.'
};

// Borrow the runner's live driver. Neither the model nor a saved trace owns the session.
export function sdkRecoveryDevice({session,context,folder,info=()=>({}),uncertain,timeout,tools=deviceTools,settle=()=>delay(240)}) {
  return ({goal,budget,record,scroll=false,contextInfo={}}) => {
    const initial=context() || native;
    const api=tools({session:session(),initialContext:initial,folder,agentOnly:true,remaining:budget,onTimeout:timeout});
    let current=initial, snapshot, stopped=false, mutated=false, complete=false, reusable=true, previous, repeats=0;
    const path=[];
    const overlay=goal==='clear-overlay';
    // Only stable plan identifiers belong in the prompt, never fixture values, raw labels or URLs.
    const code=value=>typeof value==='string' && /^[a-z][a-z-]{0,60}$/.test(value)?value:undefined;
    const prior=Array.isArray(contextInfo.recentSteps)?contextInfo.recentSteps.slice(-4).map(code).filter(Boolean):[];
    const plan={page:code(contextInfo.currentPage),previous:code(contextInfo.previousPage),step:code(contextInfo.activeStep),
      expected:code(contextInfo.expected),origin:code(contextInfo.origin),prior};
    const guard=()=>{
      if (uncertain() || stopped || budget()<150) throw Error('device unavailable');
    };
    async function observe(surface) {
      guard();
      const isNative=surface===native;
      if (!isNative && (await api.invoke('get_native_elements')).blocked) throw Error('protected native surface');
      const data=await api.invoke(isNative?'get_native_elements':'get_web_elements');
      const screen=safeScreen(data,goal).summary;
      const dialog=data.elements.filter(e=>e.dialog);
      let elements=dialog.length?dialog:data.elements;
      if (data.blocked || ['protected','loading'].includes(screen.kind) || elements.some(e=>protectedText.test(e.label))) throw Error('protected screen');
      if (overlay && !dialog.length) elements=[];
      // Only present controls and dialog text. Never forward the full page, card content or user-entered values.
      elements=elements.filter(e=>e.dialog || e.clickable || e.search).map(e=>{
        const forbidden=sensitive.test(`${e.label} ${e.context??''}`) || /\d{6,}|切换账号|学生管理|学员管理/.test(e.label);
        return {...e,clickable:e.clickable&&!forbidden,search:!!e.search&&!forbidden};
      });
      const kind=isNative?'native':'web';
      const signature=digest([kind,data.page,elements.map(e=>[key(e),e.clickable,e.search])]);
      return {elements,signature,kind,dialog:!!dialog.length,surface:data.surface};
    }
    async function act(name,args,surface,expected,target,source) {
      const before=await observe(surface);
      if (before.signature!==expected || complete || (overlay && !before.dialog)) throw Error('stale screen');
      if (target) {
        const matches=before.elements.filter(e=>key(e)===target && (name==='input_text'?e.search:e.clickable));
        if (matches.length!==1) throw Error('ambiguous target');
        args={...args,id:matches[0].id};
      }
      if (before.dialog && name!=='click_element') throw Error('dialog only');
      guard();
      mutated=true;
      let result;
      try { result=await api.invoke(name,args); }
      catch (error) { stopped=true;timeout();throw error; }
      const entry={action:name,source,changed:false};record.actions.push(entry);
      await settle();
      const after=await observe(surface);
      entry.changed=before.signature!==after.signature;
      complete=overlay && !after.dialog;
      const step={action:name,surface:before.kind,before:before.signature,after:after.signature,
        ...(target?{target}:{}),...(name==='scroll_page'?{direction:args.direction}:{})};
      if (!replayable(step) || current!==initial || surface!==initial || path.length && path.at(-1).after!==step.before) reusable=false;
      path.push(step);
      const fingerprint=digest(step);
      repeats=entry.changed?0:previous===fingerprint?repeats+1:1;
      previous=fingerprint;
      if (repeats>=2) stopped=true;
      return result;
    }
    async function invoke(name,args={}) {
      guard();
      const last=snapshot;snapshot=undefined;
      if (reads.has(name) || name==='verify_step' || name==='wait_for_element') {
        const surface=name==='get_native_elements' || args.native?native:current;
        const end=Date.now()+(name==='wait_for_element'?Math.min(args.timeoutMs??5000,budget()):0);
        do {
          const view=await observe(surface);
          const elements=view.elements.map(({context,...e})=>e).filter(e=>!args.filter || e.label.includes(args.filter));
          if (reads.has(name)) {
            snapshot=view;
            return {surface,total:elements.length,elements};
          }
          if (elements.some(e=>e.label.includes(args.text))) return {matched:true};
          if (Date.now()>=end) return {matched:false};
          await delay(250);
        } while (true);
      }
      if (name==='switch_context') {
        let result;
        try {result=await api.invoke(name,args);}
        catch (error) {stopped=true;timeout();throw error;}
        current=result.context;
        return result;
      }
      if (name==='get_webviews') {
        const data=await api.invoke(name,args);
        return {webviews:data.webviews.map(({id,url})=>({id,url}))};
      }
      if (!mutations.has(name)) throw Error('unsupported');
      const el=last?.elements.find(e=>e.id===args.id);
      if (['click_element','input_text'].includes(name) && !el) throw Error('stale target');
      const surface=name==='go_back'||name==='get_playback_progress'?native:el?last.surface:current;
      const view=el?last:await observe(surface);
      return act(name,args,surface,view.signature,el && key(el),'sdk');
    }
    const authorize=(name,args)=>!uncertain() && !stopped && budget()>=150 && (!complete || !mutations.has(name)) &&
      (!overlay || ['get_device_info','get_web_elements','get_screenshot','click_element','verify_step','wait_for_element'].includes(name) && !args.native) &&
      (name!=='scroll_page' || scroll) && (name!=='get_playback_progress' || goal==='lesson-video');
    const device=deviceChannel({invoke,initialContext:initial,info:info(),authorize});
    return {
      device,
      prompt:`Original script context (for reference only): ${JSON.stringify(plan)}. ${goals[goal]??goals.navigation} Start with ${initial===native?'get_native_elements':'get_web_elements'}({}). ${overlay?'Only the dialog is visible to you. An empty list means the dialog is gone.':''} Never select a student, login, take photos, or interact with submissions. Stop after at most 5 changes.`,
      changed:()=>mutated,
      steps:()=>reusable&&!stopped?path:[],
      async restore() {
        if (current!==initial && !uncertain()) {
          try {await api.invoke('switch_context',{id:initial});current=initial;}
          catch (error) {timeout();throw error;}
        }
        if (uncertain()) throw Error('session uncertain');
      },
      async replay(steps) {
        if (!Array.isArray(steps) || !steps.length || steps.length>5 || !steps.every(replayable)) return false;
        if (steps.some((s,i)=>s.surface!==(initial===native?'native':'web') || !authorize(s.action,{}) ||
          i>0 && steps[i-1].after!==s.before)) return false;
        for (const step of steps) {
          const {action,direction,target,before,after}=step;
          if (!authorize(action,{})) return false;
          if (!path.length && (await observe(initial)).signature!==before) return false;
          await act(action,direction?{direction}:{},initial,before,action==='click_element'?target:undefined,'replay');
          if (path.at(-1).after!==after) return false;
        }
        return true;
      }
    };
  };
}
