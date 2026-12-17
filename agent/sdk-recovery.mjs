import {stableRead} from './page-stability.mjs';
import { setTimeout as delay } from 'node:timers/promises';
import { deviceTools } from '../ios-mcp-device.mjs';
import { deviceChannel, sensitive } from './sdk-device.mjs';
import { actionPolicy } from './action-policy.mjs';
import { digest, safeScreen } from './device.mjs';

const native = 'NATIVE_APP';
const reads = new Set(['get_native_elements','get_web_elements']);
const mutations = new Set(['click_element','input_text','scroll_page','go_back','get_playback_progress']);
const protectedText = /支付密码|银行卡|签订合同|相机|拍照|上传照片|重拍|提交作业|作业提交|付款码|选择学生|切换学生|密码|验证码|登录|隐私协议|授权|绑定手机|正在上传|正在批改|判题中|确认提交|未能识别到题目|选择学员|切换学员|password|sign in/i;
const key = el => digest([el.role,el.label,el.context,!!el.dialog]);
const hash = value => typeof value==='string' && /^[a-f0-9]{24}$/.test(value);
const replayable = s => s && hash(s.before) && hash(s.after) && s.before!==s.after && ['web','native'].includes(s.surface) &&
  (s.action==='switch_context' && hash(s.target) && ['native','web'].includes(s.to) || s.action==='click_element' && hash(s.target) || s.action==='scroll_page' && ['down','up'].includes(s.direction) || s.action==='go_back');
const goals = {
  'clear-overlay':'Dismiss only the obstructing informational overlay. Stop immediately when the dialog is gone. Do not click the underlying navigation target.',
  learning:'Restore the 学习 page.', courses:'Restore the 全部课程 page.', profile:'Restore the 我的 page without changing accounts.',
  'find-list-item':'Reveal the obstructed course list. Do not choose a course or lesson.',
  fault:'Recover the failed UI observation using reversible navigation, scrolling or dismissal. Stop immediately when goalReached is true. Never perform the underlying business action.',
  navigation:'Remove a reversible obstruction from the current page. Do not guess the next business action.'
};

// Borrow the runner's live driver. Neither the model nor a saved trace owns the session.
export function sdkRecoveryDevice({session,context,folder,log=console.log,onTransition,info=()=>({}),uncertain,timeout,tools=deviceTools,settle=()=>delay(240)}) {
  return ({goal,budget,record,scroll=false,contextInfo={},faultLabel,verifyAction,route,terms=[],onBranch,verifiedEntry=false,maxActions=12}) => {
    const initial=context() || native;
    const api=tools({session:session(),initialContext:initial,folder,agentOnly:true,remaining:budget,onTimeout:timeout});
    let current=initial, snapshot, stopped=false, mutated=false, complete=verifiedEntry, reusable=true, previous, repeats=0;
    const path=[];
    const explored=new Set();
    const rootLabels=new Set();
    const branches=new Set();
    const exploring=Boolean(faultLabel && !route && (terms.length || contextInfo.monitor));
    const edge=(signature,target)=>`${signature}:${target}`;
    const canExplore=el=>el.clickable && /^(Button|Link|Tab|Cell|StaticText|button|a|tab|link|course-card|div|radio|RadioButton)$/.test(el.role);

    const overlay=goal==='clear-overlay';
    if (route && ((route.surface==='web')!==(initial!==native) || sensitive.test(route.button) || !/^[\p{Script=Han}]{2,12}$/u.test(route.button) ||
        !/^[\p{Script=Han}]{2,16}$/u.test(route.destination))) throw Error('untrusted navigation');
    let task=route?`The host verified the current observation independently. Test one reversible navigation. Observe the current surface and click the unique ${route.role??'Button'} labeled ${route.button} once to reach ${route.destination}. Do not tap the selected tab or a StaticText. The host will check the destination. Stop after the tap.`:goals[goal]??goals.navigation;
    if(exploring)task=goals.fault+` Explore the unexpected screen as a graph of reversible navigation. Follow safe buttons and links related to the regression topics ${JSON.stringify(terms.slice(0,40))}. Read each destination, continue through its safe entries, backtrack from a dead end, then try a different unvisited entry. Do not repeat an edge. The host separately records new relevant destinations. Keep trying to restore the original check. Stop on goalReached or if no safe route remains.`;
    // Only stable plan identifiers belong in the prompt, never fixture values, raw labels or URLs.
    const code=value=>typeof value==='string' && /^[a-z][a-z-]{0,60}$/.test(value)?value:undefined;
    const prior=Array.isArray(contextInfo.recentSteps)?contextInfo.recentSteps.slice(-4).map(code).filter(Boolean):[];
    const plan={page:code(contextInfo.currentPage),previous:code(contextInfo.previousPage),step:code(contextInfo.activeStep),
      expected:code(contextInfo.expected),origin:code(contextInfo.origin),prior};
    // A short static wait description is useful to the model. Do not send exception text or fixture values.
    if (faultLabel)plan.failedObservation=/^[\p{Script=Han}「」 ，、]{1,56}$/u.test(faultLabel) ? faultLabel :
      /^[a-zA-Z.]{1,60}$/.test(faultLabel)?faultLabel:'Restore the current page for the original UI check';
    if(contextInfo.monitor){
      plan.handoff=contextInfo.monitor;
      task+=` The script is suspended. Use the handoff log as past observations only. Never repeat completed writes. Inspect current native and WebView state and choose reversible actions. Stop when the original host check succeeds.`;
    }
    if(contextInfo.goals?.length)plan.regression={goals:contextInfo.goals,requirements:contextInfo.requirements,
      knownBranches:contextInfo.covered,remaining:contextInfo.remaining,permission:'reversible navigation only'};
    const guard=()=>{
      if (uncertain() || stopped || budget()<150) throw Error('device unavailable');
    };
    async function observe(surface,settling=false) {
      guard();
      const isNative=surface===native;
      if (!isNative && (await api.invoke('get_native_elements')).blocked) throw Error('protected native surface');
      const data=await api.invoke(isNative?'get_native_elements':'get_web_elements');
      const screen=safeScreen(data,goal).summary;
      const dialog=data.elements.filter(e=>e.dialog);
      let elements=dialog.length?dialog:data.elements;
      if (data.blocked || screen.kind==='protected' || elements.some(e=>protectedText.test(e.label)))throw Error('protected screen');
      if (data.loading || screen.kind==='loading'){
        if(settling)return;
        throw Error('loading screen');
      }
      const checkout=elements.some(e=>/确认订单|确认支付|立即付[款费]|立即支付|去结算|支付方式|微信支付|支付宝支付/.test(e.label)) &&
        !elements.some(e=>e.label==='我的订单');
      if (overlay && !dialog.length && !exploring) elements=[];
      // Only present controls and dialog text. Never forward the full page, card content or user-entered values.
      elements=elements.filter(e=>e.dialog || e.clickable || e.search).map(e=>{
        const policy=actionPolicy(e,contextInfo.choices);
        // On a checkout surface an unknown control may create a real order.
        const navigation=/^(返回|后退|关闭|取消|查看优惠券|优惠券|查看地址|收货地址|优惠方案|去选课|查看订单详情|待付款|待支付|Back)$/i;
        const forbidden=!policy.allowed || checkout && policy.level===1 && !navigation.test(e.label);
        return {...e,clickable:e.clickable&&!forbidden,search:!!e.search&&!forbidden};
      });
      if(exploring)elements=elements.map(e=>({...e,clickable:canExplore(e) &&
        !(e.role==='StaticText' && elements.some(other=>other.role==='Button' && other.label===e.label))}));
      if(route && !complete) {
        const matches=elements.filter(e=>e.role===(route.role??'Button') && e.label===route.button && e.clickable && !e.dialog);
        elements=elements.map(e=>({...e,clickable:matches.length===1 && matches[0]===e,search:false}));
      }
      const kind=isNative?'native':'web';
      const signature=digest([kind,data.page,elements.map(e=>[key(e),e.clickable,e.search])]);
      // Include read-only titles in the local oracle even when they are not clickable.
      const markers=data.elements.filter(e=>!e.dialog && e.label && !sensitive.test(e.label));
      return {elements,markers,signature,kind,dialog:!!dialog.length,surface:data.surface};
    }
    async function stableObservation(surface){
      if(!exploring)return observe(surface);
      return stableRead(()=>observe(surface,true),{surface:'SDK',key:view=>view?.signature,
        timeout:Math.min(15000,budget()-150),sleep:settle});
    }
    function transition(step){
      const edge={...step,changed:step.before!==step.after};
      if(exploring){
        (record.exploration??=[]).push(edge);
        onTransition?.(edge);
      }
    }
    // Store a URL-path fingerprint only. WebView handles are private to a session.
    const viewKey=view=>digest(['web',view.url?.split(/[?#]/)[0]]);
    const nativeKey=digest(['native']);
    async function changeContext(id,source,saved) {
      guard();
      if(route || record.actions.length>=maxActions)throw Error('context change unavailable');
      let target=nativeKey;
      if(saved)target=saved.target;
      if(target!==nativeKey || (!saved && id!==native)) {
        const {webviews}=await api.invoke('get_webviews');
        const view=saved?webviews.find(v=>viewKey(v)===target):webviews.find(v=>v.id===id);
        if(!view?.url || webviews.filter(v=>viewKey(v)===viewKey(view)).length!==1)throw Error('ambiguous WebView');
        target=viewKey(view);id=view.id;
      } else id=native;
      if(current===id)return {context:current};
      const before=await observe(current);
      if(saved && before.signature!==saved.before)return;
      try {current=(await api.invoke('switch_context',{id})).context;}
      catch(error){stopped=true;timeout();throw error;}
      const after=await stableObservation(current);
      record.actions.push({action:'switch_context',source,changed:before.signature!==after.signature});
      const step={action:'switch_context',surface:before.kind,to:after.kind,target,before:before.signature,after:after.signature};
      transition(step);
      if(path.length && path.at(-1).after!==step.before || !replayable(step))reusable=false;
      const ancestor=path.findIndex(s=>s.before===step.after);
      if(ancestor>=0)path.splice(ancestor);else path.push(step);
      return {context:current};
    }
    async function act(name,args,surface,expected,target,source) {
      const before=await observe(surface);
      if (before.signature!==expected || complete || (overlay && !exploring && !before.dialog)) throw Error('stale screen');
      if(exploring && !record.actions.length)for(const e of before.markers)rootLabels.add(key(e));
      if(exploring && source==='sdk' && target && explored.has(edge(expected,target)))throw Error('already visited');
      if (target) {
        const matches=before.elements.filter(e=>key(e)===target && (name==='input_text'?e.search:e.clickable));
        if (matches.length!==1) throw Error('ambiguous target');
        args={...args,id:matches[0].id};
      }
      if (route && (name!=='click_element' || !target || mutated)) throw Error('invalid navigation');
      if (before.dialog && name!=='click_element') throw Error('dialog only');
      guard();
      if(record.actions.length>=maxActions)throw Error('operation limit');
      if(target)explored.add(edge(expected,target));
      mutated=true;
      let result;
      try { result=await api.invoke(name,args); }
      catch (error) { stopped=true;timeout();throw error; }
      const entry={action:name,source,surface:before.kind,changed:false};
      if(name==='scroll_page')entry.direction=args.direction;
      if(name==='click_element')entry.target=route?.button??(before.dialog?'弹窗控件':'导航控件');record.actions.push(entry);
      log(`[Agent ${record.actions.length}/${maxActions}] ${source} · ${route?.button??name}`);
      await settle();
      if (route) {
        // Use a stable destination proof, never the dynamic list of products or a WebView id.
        entry.target=route.button;
        const until=Date.now()+Math.min(10000,budget());
        do {
          guard();
          if (await verifyAction()) {
            complete=true;entry.changed=true;
            path.push({action:name,surface:before.kind,before:before.signature,target,after:digest(['destination',route.destination])});
            return {...result,goalReached:true};
          }
          await delay(350);
        } while(Date.now()<until);
        reusable=false;stopped=true;
        return result;
      }
      let after;
      try {after=await stableObservation(surface);}
      catch (error) {reusable=false;stopped=true;throw error;}
      entry.changed=before.signature!==after.signature;
      entry.to=after.kind;
      log(`[页面复核] ${after.kind==='web'?'H5':'原生'} · ${entry.changed?'页面已变化':'页面未变化'}`);
      complete=overlay && !after.dialog;
      if (verifyAction && current===initial && surface===initial && !stopped && !uncertain()) {
        complete=await verifyAction();
      }
      const step={action:name,surface:before.kind,before:before.signature,after:after.signature,
        ...(target?{target}:{}),...(name==='scroll_page'?{direction:args.direction}:{})};
      transition(step);
      if (surface!==current || (path.length && path.at(-1).after!==step.before)) reusable=false;
      if (entry.changed) {
        // A return to an ancestor closes a detour. Exclude it from the repair.
        const ancestor=path.findIndex(s=>s.before===step.after);
        if(ancestor>=0)path.splice(ancestor);
        else if(replayable(step))path.push(step);
        else reusable=false;
      }
      if (exploring && source==='sdk' && reusable && !complete && path.length && entry.changed &&
          !after.dialog && name==='click_element' && !branches.has(after.signature)) {
        const novel=after.markers.filter(e=>!rootLabels.has(key(e)) && !before.markers.some(old=>key(old)===key(e)));
        const topic=terms.find(word=>novel.some(e=>e.label.includes(word)));
        const marker=topic && novel.find(e=>e.label.includes(topic));
        if(marker) {
          await settle();
          const stable=await observe(surface);
          if (stable.signature===after.signature && stable.markers.some(e=>key(e)===key(marker))) {
            branches.add(after.signature);
            await onBranch?.([...path],{type:'marker',topic,marker:key(marker)});
          }
        }
      }
      const fingerprint=digest(step);
      repeats=entry.changed?0:previous===fingerprint?repeats+1:1;
      previous=fingerprint;
      if (repeats>=2) stopped=true;
      return complete?{...result,goalReached:true}:result;
    }
    async function invoke(name,args={}) {
      guard();
      const last=snapshot;snapshot=undefined;
      if (reads.has(name) || name==='verify_step' || name==='wait_for_element') {
        const surface=name==='get_native_elements' || args.native?native:current;
        const end=Date.now()+(name==='wait_for_element'?Math.min(args.timeoutMs??5000,budget()):0);
        do {
          const view=await observe(surface);
          const elements=view.elements.filter(el=>!args.filter || el.label.includes(args.filter)).map(el=>{
            const {context,...item}=el;
            if(exploring && explored.has(edge(view.signature,key(el))))item.clickable=false;
            return item;
          });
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
        if(exploring)return changeContext(args.id,'sdk');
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
      (!route || (!mutated && ['get_device_info',initial===native?'get_native_elements':'get_web_elements','click_element'].includes(name))) &&
      (!faultLabel || name!=='input_text') &&
      (!overlay || exploring || ['get_device_info','get_web_elements','get_screenshot','click_element','verify_step','wait_for_element'].includes(name) && !args.native) &&
      (name!=='scroll_page' || scroll) && (name!=='get_playback_progress' || goal==='lesson-video');
    const device=deviceChannel({grants:contextInfo.choices,invoke,initialContext:initial,info:info(),authorize,maxActions,maxCalls:Math.max(24,maxActions*4)});
    // If a model ends its turn on a safe, unfinished branch, continue the search
    // locally. Only navigate through unique links/buttons. No blind coordinate taps.
    async function continueSearch() {
      if(!exploring || stopped || complete || current!==initial || !reusable)return;
      const back=/^(返回|后退|Back|icon[ ._]back|上一步)$/i;
      while(!complete && !stopped && !uncertain() && budget()>2500 && record.actions.length<maxActions) {
        const data=await device.call(initial===native?'get_native_elements':'get_web_elements');
        if(!data.elements || !snapshot)return;
        const candidates=data.elements.filter(e=>e.clickable && /^(Button|Link|Tab|button|a|tab)$/.test(e.role) &&
          data.elements.filter(other=>other.clickable && other.label===e.label).length===1);
        const preferred=candidates.filter(e=>!back.test(e.label) && (snapshot.dialog?
          /^(关闭|跳过|稍后再说|知道了|我知道了|下一步|继续了解)$/.test(e.label):
          terms.some(t=>e.label.includes(t)) || /^(查看|打开|进入|展开|更多|浏览|了解|下一页|全部|前往)/.test(e.label)));
        const target=preferred[0] ?? (path.length?candidates.find(e=>back.test(e.label)):null);
        if(!target)return;
        const count=record.actions.length;
        const result=await device.call('click_element',{id:target.id});
        if(record.actions.length>count)record.actions.at(-1).source='local-search';
        if(result.error || !reusable)return;
      }
    }
    return {
      device,continueSearch,
      async inspectNext() {
        if(!route?.view || route.destination!=='课程列表' || !complete || budget()<16000 || uncertain())return;
        const view=route.view;
        const before=(await api.invoke('get_webviews')).webviews;
        if(!before.some(v=>v.id===view && /\/parent\/classList\/?(?:[?#]|$)/.test(v.url)))return;
        current=(await api.invoke('switch_context',{id:view})).context;
        if(current!==view)throw Error('WebView changed');
        const until=Date.now()+Math.min(27000,budget()-2000);
        do {
          const first=(await observe(view)).elements.find(e=>e.role==='course-card');
          if(first?.clickable) {
            const fresh=(await observe(view)).elements.find(e=>e.role==='course-card');
            if(!fresh?.clickable || key(fresh)!==key(first))return;
            if(!actionPolicy(fresh).allowed || record.actions.length>=maxActions)return;
            guard();
            await api.invoke('click_element',{id:fresh.id});
            const action={action:'click_element',target:'第一门课程',source:'local-search',changed:false};
            record.actions.push(action);
            log('[自主探索] 进入课程列表，点击第一门课程');
            while(Date.now()<until){
              await delay(450);
              const views=(await api.invoke('get_webviews')).webviews;
              if(views.some(v=>/\/parent\/h5classdetail\/?(?:[?#]|$)/i.test(v.url) && !before.some(old=>old.id===v.id && old.url===v.url))){
                action.changed=true;record.extension='课程详情';
                log('[自主探索] 已核对新课程详情页，停止于加购前');return;
              }
            }
            return;
          }
          await delay(350);
        }while(Date.now()<until);
      },
      prompt:`Original script context (for reference only): ${JSON.stringify(plan)}. ${task} Start with ${initial===native?'get_native_elements':'get_web_elements'}({}). ${overlay&&!exploring?'Only the dialog is visible to you. An empty list means the dialog is gone.':''} Never select a student, login, take photos, or interact with submissions. Stop after at most ${maxActions} changes.`,
      changed:()=>mutated,
      steps:()=>reusable&&!stopped?path:[],
      async confirms(expect) {
        if (expect.type==='destination')return Boolean(route && digest(['destination',route.destination])===expect.destination && await verifyAction());
        const view=await observe(current);
        return expect.type==='marker' && view.signature===path.at(-1)?.after && view.markers.some(e=>key(e)===expect.marker && e.label.includes(expect.topic));
      },
      async restore() {
        if (current!==initial && !uncertain()) {
          try {await api.invoke('switch_context',{id:initial});current=initial;}
          catch (error) {timeout();throw error;}
        }
        if (uncertain()) throw Error('session uncertain');
      },
      async replay(steps) {
        if (!Array.isArray(steps) || !steps.length || steps.length>maxActions || !steps.every(replayable)) return false;
        if (steps.some((s,i)=>s.surface!==(i?(steps[i-1].to??steps[i-1].surface):(initial===native?'native':'web')) || !authorize(s.action,{}) ||
          i>0 && steps[i-1].after!==s.before)) return false;
        for (const step of steps) {
          const {action,direction,target,before,after}=step;
          if (!authorize(action,{})) return false;
          if (!path.length && (await observe(initial)).signature!==before) return false;
          if(action==='switch_context') {
            if(!await changeContext(null,'replay',step))return false;
          } else await act(action,direction?{direction}:{},current,before,action==='click_element'?target:undefined,'replay');
          if (path.at(-1)?.after!==after) return false;
        }
        return true;
      }
    };
  };
}
