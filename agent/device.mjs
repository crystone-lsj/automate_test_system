import { layoutImage } from './layout.mjs';
import { createHash } from 'node:crypto';
import { AsyncLocalStorage } from 'node:async_hooks';
import { deviceTools } from '../ios-mcp-device.mjs';
import { setTimeout as delay } from 'node:timers/promises';

export const digest = value => createHash('sha256').update(JSON.stringify(value)).digest('hex').slice(0,24);
export function exclusiveDevice() {
  const context = new AsyncLocalStorage();
  let owner;
  return {
    assertOwner() {
      if (context.getStore() !== owner) throw Error('当前设备控制权已交接');
    },
    async borrow(run) {
      if (owner) throw Error('已有接管任务');
      owner = Symbol('checkpoint');
      try { return await context.run(owner,run); } finally { owner=undefined; }
    },
    busy: () => Boolean(owner),
  };
}

// Only canonical operations leave the machine. Never put arbitrary UI strings into a prompt.
const navigation = [
  ['open-learning', /^(学习|学习中心|我的学习|学习任务|学习空间)$/],
  ['open-courses', /^(全部课程|所有课程|查看全部课程|课程总览|全部班课|完整课程列表)$/],
  ['open-profile', /^(我的|个人中心|我的主页)$/],
];
const dismiss = /^(稍后|稍后再说|下次再说|以后再说|先不了|我明白了|知道啦|我知道了|知道了|明白了|跳过|关闭|暂不体验|暂不查看|先逛逛|进入学习|开始体验|完成引导|下一步|继续了解|Got it|Skip|Notnow)$/i;
const danger = /付款|支付|下单|购买|提交|重拍|拍照|删除|退出|注销|隐私|密码|验证码|授权|同意|绑定|协议|登录|扣款|充值|放弃|订单|pay now|submit|delete|sign out|password|agree/i;
const guide = /新手|导览|指引|引导|功能介绍|使用说明|功能上线|功能升级|更新说明|新功能|欢迎体验|小贴士|体验提示|温馨提示|操作提示/;
const normalize = value => (value ?? '').replace(/\s+/g,'').trim();
export function classifyPage(value) {
  const text = String(value ?? '');
  for (const [id,rule] of [['courses',/totalSession|全部课程/],['course',/lessonDetail|课程详情/],['learning',/learningIndex|学习任务|^学习$/],
    ['exploration',/afterClass\/optional|专属探索/],['practice',/afterClass\/required|巩固练习/],['profile',/我的|个人中心/],['home',/首页|启动|重启|起始页/]]) {
    if (rule.test(text)) return id;
  }
  return 'unknown';
}
export function recoveryGoal(label, goal) {
  if (goal === 'clear-overlay') return 'clear-overlay';
  if (goal === 'play-lesson-video') return 'lesson-video';
  if (goal === 'find-list-item') return 'find-list-item';
  if (/全部课程/.test(label)) return 'courses';
  if (/学习页|学习任务|底部「学习」|学习首屏/.test(label)) return 'learning';
  if (/打开我的|我的页/.test(label)) return 'profile';
  return 'navigation';
}
export function safeScreen(observation, goal, {readOnly=false,scroll=false}={}) {
  const web=observation.surface !== 'NATIVE_APP';
  const elements=observation.elements;
  const texts=elements.map(el=>normalize(el.label));
  const page=classifyPage(observation.page+' '+observation.title);
  const dialog=elements.filter(el=>el.dialog);
  const scoped=dialog.length ? dialog : elements;
  const intro=scoped.some(el=>guide.test(el.label));
  const protectedPage=observation.blocked || (intro && scoped.some(el=>danger.test(el.label))) || scoped.some(el=>danger.test(el.label) && (el.dialog || !web && !el.clickable && /验证码|隐私|密码|确认提交|支付密码|退出登录/.test(el.label)));
  const loading=observation.loading || texts.some(t=>/^(上传中|批改中|判题中|加载中|正在加载|正在上传)[.。…]*$/.test(t));
  const targets=new Map();
  const add=(action,el)=>targets.set(action,targets.has(action)?null:el);
  if (!readOnly && !protectedPage && !loading) {
    for (const el of scoped) {
      if (!el.clickable || danger.test(el.label) || !/^(Button|button|Link|a|Tab|tab|div|StaticText)$/.test(el.role)) continue;
      const text=normalize(el.label);
      if (intro || dialog.length) {
        if (!intro || !dismiss.test(text)) continue;
        add(/^(下一步|继续了解)$/.test(text)?'next-intro':/稍后|下次|以后|先不|暂不|Notnow/i.test(text)?'dismiss-later':'dismiss-intro',el);
      } else {
        for (const [action,regex] of navigation) {
          if (regex.test(text) && (goal===action.slice(5) || (goal==='courses' && action==='open-learning'))) add(action,el);
        }
      }
    }
    if (web && scroll && !intro && !dialog.length && ['learning','courses','course'].includes(page)) add('scroll-down',{scroll:true});
  }
  for (const [action,target] of targets) if (!target) targets.delete(action);
  const actions=[...targets.keys()].sort();
  const summary={surface:web?'web':'native',page,kind:protectedPage?'protected':loading?'loading':intro?'intro':dialog.length?'dialog':'navigation',
    controls:elements.length,actions};
  const signature=digest([summary.surface, page, summary.kind, actions, scoped.map(el=>[el.role,el.label,el.context,el.clickable])]);
  return {signature,summary,targets};
}

export function recoveryDevice({session,context,uncertain,folder,timeout,tools=deviceTools}) {
  return async function observe(goal,options={}) {
    const current=context() || 'NATIVE_APP';
    const api=tools({session:session(),initialContext:current,agentOnly:true,folder,onTimeout:timeout,remaining:options.budget});
    let native, web, failed=uncertain();
    // Read WDA first. An unconfirmed prior command never authorizes a second mutation.
    native=await api.invoke('get_native_elements');
    if (!failed && !options.readOnly && current!=='NATIVE_APP') {
      try {web=await api.invoke('get_web_elements');} catch {failed=true;}
    }
    const primary=web && !native.blocked ? web : native;
    if (primary.total>primary.elements.length) primary.blocked=true;
    const state=safeScreen(primary,goal,{...options,readOnly:failed || uncertain() || options.readOnly});
    state.summary.nativeControls=native.total;
    if (web) state.summary.webControls=web.total;
    if (failed) state.summary.kind='unconfirmed';
    // Diagnostic evidence is a fixed set of flags, never raw page text or a screenshot.
    const labels=[...native.elements,...(web?.elements??[])].map(e=>normalize(e.label));
    const signals={player:labels.includes('播放速度'),clockCount:labels.filter(s=>/^\d{1,2}:\d{2}(:\d{2})?$/.test(s)).length,
      topicUnrecognized:labels.includes('未能识别到题目'),retryPhoto:labels.includes('重新拍照'),
      networkError:labels.some(s=>/网络异常|请求失败|网络连接失败|上传失败/.test(s))};
    return {signature:state.signature,summary:state.summary,signals,layout:()=>layoutImage(primary.elements),async execute(action){
      const target=state.targets.get(action);
      if (!target || (context() || 'NATIVE_APP')!==current || uncertain()) return false;
      if (target.scroll) await api.invoke('scroll_page',{direction:'down'});
      else await api.invoke('click_element',{id:target.id});
      await delay(220);
      return true;
    }};
  };
}
