import {visualDOM} from './agent/visual-surface.mjs';
import { mcpSegments } from './replay/mcp-segments.mjs';
import { createHash, randomUUID } from 'node:crypto';
import { appendFile, mkdir } from 'node:fs/promises';
import { join } from 'node:path';
import { setTimeout as delay } from 'node:timers/promises';
import { bundleId, request, wdaPort } from './ios-device-session.mjs';
import {actionPolicy} from './agent/action-policy.mjs';

const digest = data => createHash('sha256').update(JSON.stringify(data)).digest('hex').slice(0, 16);
export const redact = value => String(value ?? '').replace(/https?:\/\/\S+/gi, '[网址]').replace(/(?:\+?86[ -]?)?1\d{2}[ -]?\d{4}[ -]?\d{4}|sk-[\w-]{12,}|[\w.+-]+@[\w.-]+\.\w+|[a-zA-Z0-9_-]{32,}/g, '[已隐藏]').slice(0, 130);
const sensitive = /支付|购买|缴费|删除|注销|下单|提交|拍照上传|确认报名|协议|授权|验证码|退出登录|充值|退费|发送|同意|密码|付款|放弃|扣款|pay now|submit|delete|sign out/i;
// A status tab is navigation. Never exempt checkout verbs, arbitrary substrings or buttons on a dialog.
export const orderTab = label => /^(待付款|待支付|已付款|已支付|已退费)$/.test(label);
// Entry points open an in-app view. Payment and order mutations are distinct.
export const commerceEntry = value => /^(?:买课|去买课|选课购课|购课|去购课|购买课程|课程购买|购课中心|选课中心|家长缴费|课程缴费|缴费中心|订单中心|我的订单|订单详情|查看订单详情|购课记录|购买记录|支付记录|去结算|结算|查看优惠券)$/.test(String(value??'').normalize('NFKC').replace(/\s/g,''));
const normal = s => String(s || '').replace(/\s+/g, ' ').trim();
const precheck = message => Object.assign(new Error(message), {code:'DEVICE_PRECHECK'});
const cleanUrl = s => { try { const u = new URL(s); return u.origin + u.pathname; } catch { return ''; } };
const native = 'NATIVE_APP';

export function nativeElements(xml,allowBusinessWrites=false,allowPaymentEntry=false,agentOwned=false) {
  const list = [];
  for (const [, role, tag] of xml.matchAll(/<XCUIElementType(\w+)\b([^>]*)>/g)) {
    const attr = key => (tag.match(new RegExp(`\\b${key}="([^"]*)"`))?.[1] || '').replace(/&#10;|&#xA;/g, ' ').replace(/&quot;/g, '"').replace(/&amp;/g, '&');
    if (attr('visible') !== 'true' || /Keyboard|Key|Application|Window|StatusBar/.test(role)) continue;
    if (/SecureTextField/.test(role) && !agentOwned) continue;
    const identifier = normal(attr('name') || attr('identifier'));
    const placeholder = normal(attr('placeholderValue'));
    const label = normal(attr('label') || identifier || placeholder || (agentOwned && /SecureTextField|TextField|TextView/.test(role) ? role : ''));
    const [x,y,width,height] = ['x','y','width','height'].map(k => Number(attr(k)));
    if (!label || width <= 0 || height <= 0 || /^(Other|WebView)$/.test(role) && label.length > 100) continue;
    const blocked = !agentOwned && [label,identifier].some(text=>sensitive.test(text) && !orderTab(text) && !commerceEntry(text) &&
      !(allowBusinessWrites && actionPolicy({label:text,role},['business-write',...(allowPaymentEntry?['payment-entry']:[])]).allowed));
    const interactive = /^(Button|Cell|Link|StaticText|Image|Tab|Other)$/.test(role) ||
      agentOwned && /^(SecureTextField|TextField|TextView)$/.test(role);
    list.push({ role, label: redact(label), identifier: redact(identifier), x, y, width, height, clickable: !blocked && attr('enabled') !== 'false' &&
      interactive && label.length < 110,
      search: agentOwned && /^(SecureTextField|TextField|TextView)$/.test(role) && attr('enabled') !== 'false' });
  }
  return list;
}

// Self-contained script executed by Appium. Selection and click use the same DOM evaluation.
function webSnapshot(command, target, expectedPage, expectedNode, isolatedRoot, agentOwned = false) {
  const root = isolatedRoot ? document.getElementById(isolatedRoot) : document;
  if (!root) return command === 'read' ? {page:'unavailable',nodes:[],blocked:true} : false;
  const shown = el => {
    const r = el.getBoundingClientRect();
    const s = getComputedStyle(el);
    return r.width > 0 && r.height > 0 && r.right > 0 && r.left < innerWidth && r.bottom > 0 && r.top < innerHeight &&
      s.display !== 'none' && s.visibility !== 'hidden' && s.opacity !== '0';
  };
  const page = location.pathname + location.hash.split('?')[0];
  if (document.visibilityState === 'hidden') return command === 'read' ? { page, blocked:true, nodes:[] } : false;
  const clean = s => (s || '').replace(/\s+/g,' ').trim().slice(0,130);
  const cards='article.bx-course-card.is-clickable,article.course-card.course-card--clickable';
  const controls = cards+',button,a,[role="button"],[role="tab"],input,textarea,[tabindex="0"],.learning-header__entry,.lesson-card__head,.course-title,.accessory-group__button,.course-header-button,.pad-video-card,.optional-video__cover,.pad-capture-card,.capture-button,.pad-submit-bar__button,.submit-button,.van-popup__close-icon';
  const all = [...root.querySelectorAll(`${controls},h1,h2,h3,.lesson-card__class-name,.lesson-card__lesson,.accessory-group__title,.accessory-group__label,.pad-optional-card__index,.pad-nav__title,.pad-page__lesson,.pad-required__tab,[aria-label],p,span,div`)].filter(el => {
    if (el.matches('input[type="hidden"],script,style') || !shown(el)) return false;
    if (!el.matches(controls) && (el.childElementCount || el.closest(controls))) return false;
    return !!clean(el.getAttribute('aria-label') || el.innerText || el.getAttribute('placeholder') || el.title);
  });
  const nodes = all.map(el => {
    const card=el.matches(cards) && /\/parent\/classList\/?$/.test(location.pathname);
    const label = clean(card?el.querySelector('.bx-course-card__title,.course-card__title')?.textContent:el.getAttribute('aria-label') || el.innerText || el.getAttribute('placeholder') || el.title);
    const r = el.getBoundingClientRect();
    const role = card?'course-card':el.getAttribute('role') || el.tagName.toLowerCase();
    const context = clean(el.closest('.lesson-card,.accessory-group__row,.pad-optional-card,.lesson-item,.optional-card')?.innerText);
    const hits = el.contains(document.elementFromPoint(r.x + r.width / 2, r.y + r.height / 2));
    const dialog = !!el.closest('[role="dialog"],[aria-modal="true"],dialog[open],.van-dialog,.van-popup,.guide-modal,.guide-popup,.guide-mask,.school-popup');
    return { role, label, context, dialog, x:Math.round(r.x),y:Math.round(r.y),width:Math.round(r.width),height:Math.round(r.height),
      clickable:(!el.matches(cards) || card && !!label) && el.matches(controls) && hits && !el.disabled && el.getAttribute('aria-disabled') !== 'true' && !el.matches('input'),
      search:(agentOwned ? el.matches('input,textarea') : el.matches('input[type="search"]')) && hits && !el.disabled && !el.readOnly };
  });
  if (command === 'click' || command === 'search' || command === 'type') {
    const i = target.index;
    if (page !== expectedPage || !nodes[i] || JSON.stringify(nodes[i]) !== expectedNode) return false;
    if (command === 'click' && nodes[i].clickable) { all[i].click(); return true; }
    if ((command === 'search' || command === 'type') && nodes[i].search) {
      const input = all[i];
      const proto = input instanceof HTMLTextAreaElement ? HTMLTextAreaElement.prototype : HTMLInputElement.prototype;
      Object.getOwnPropertyDescriptor(proto,'value').set.call(input,target.text);
      input.dispatchEvent(new Event('input',{bubbles:true}));
      input.dispatchEvent(new Event('change',{bubbles:true}));
      return true;
    }
    return false;
  }
  if (command === 'scroll') {
    const containers = [...document.querySelectorAll('.session-container-native,.learning-tasks,.van-list,main,section,div')]
      .filter(el => shown(el) && el.scrollHeight > el.clientHeight + 5 && /auto|scroll/.test(getComputedStyle(el).overflowY))
      .sort((a,b) => b.clientHeight * b.clientWidth - a.clientHeight * a.clientWidth);
    const el = containers[0] || document.scrollingElement;
    const before = el.scrollTop;
    el.scrollTop += (target === 'down' ? 1 : -1) * Math.round(el.clientHeight * 0.72);
    return { moved: before !== el.scrollTop, atTop: el.scrollTop <= 2, atBottom: el.scrollTop + el.clientHeight >= el.scrollHeight-2 };
  }
  const loading=[...root.querySelectorAll('[aria-busy="true"],.van-loading,.van-skeleton,[class*="skeleton" i]')].some(shown);
  return { page, title:isolatedRoot ? 'Lab' : document.title, nodes, loading };
}

// Serialized in the active app WebView. A local script supplies the selector,
// never model output. Return only geometry and flags, never order or account data.
export function webTarget({selector,text,scope},direction,expectedPage) {
  const page=location.pathname+location.hash.split('?')[0];
  const root=scope?document.querySelector(scope):document;
  if(!root || document.visibilityState==='hidden' || (expectedPage && expectedPage!==page))return {blocked:true};
  const rendered=e=>e.getClientRects().length>0 && getComputedStyle(e).visibility!=='hidden' && getComputedStyle(e).opacity!=='0';
  if([...document.querySelectorAll('[aria-modal="true"],dialog[open],.van-overlay,.van-dialog')].some(rendered))return {blocked:true};
  const matches=[...root.querySelectorAll(selector)].filter(e=>!text || e.textContent.trim()===text);
  const shown=matches.filter(rendered);
  const el=shown[0];
  const rect=el?.getBoundingClientRect();
  const x=rect && rect.left+rect.width/2,y=rect && rect.top+rect.height/2;
  const visible=!!el && x>=0 && y>=0 && x<innerWidth && y<innerHeight && el.contains(document.elementFromPoint(x,y));
  const scrollable=e=>e && e.clientHeight>0 && e.scrollHeight>e.clientHeight+2 && /auto|scroll|overlay/.test(getComputedStyle(e).overflowY);
  let box=el?.parentElement;
  while(box && !scrollable(box))box=box.parentElement;
  const doc=document.scrollingElement||document.documentElement;
  if(!box){
    const candidates=[...root.querySelectorAll('main,section,div,ul')].filter(e=>scrollable(e) && rendered(e) && e.clientWidth>=innerWidth*.4 && e.clientHeight>=innerHeight*.2);
    if(root!==document && scrollable(root))candidates.push(root);
    if(doc.scrollHeight>doc.clientHeight+2)candidates.push(doc);
    box=candidates.sort((a,b)=>b.clientHeight*b.clientWidth-a.clientHeight*a.clientWidth)[0]??doc;
  }
  const top=box.scrollTop,max=Math.max(0,box.scrollHeight-box.clientHeight);
  const center=(box===doc?0:box.getBoundingClientRect().top)+Math.min(innerHeight,box.clientHeight)*.45;
  const state={page,found:!!matches.length,hidden:!!matches.length&&!el,ambiguous:shown.length>1,
    disabled:!!el?.closest(':disabled,[aria-disabled="true"]'),visible,position:Math.round(top),
    atTop:top<=2,atBottom:top>=max-2,scrollable:max>2,direction:el?(y<center?'up':'down'):undefined};
  if(direction && !visible && !state.disabled && !state.ambiguous && !state.hidden){
    if(el)el.scrollIntoView({block:'center',inline:'nearest',behavior:'instant'});
    else box.scrollTop=top+(direction==='down'?1:-1)*Math.max(1,Math.round(box.clientHeight*.6));
  }
  return state;
}

const webScript = `return (${webSnapshot.toString()})(...arguments);`;
export function deviceTools({ session, folder, caseRepo, initialContext = native, isolatedRoot, agentOnly = false, agentOwned = false, allowBusinessWrites = false, allowPaymentEntry = false, remaining, onTimeout = () => {}, call = request, wdaFetch = fetch }) {
  const directGrants=['business-write',...(allowPaymentEntry?['payment-entry']:[])];
  let wdaId, snapshot, context = initialContext, playerSeen = false;
  function budget(limit) {
    if (!remaining) return limit;
    const ms = Math.floor(Math.min(limit, remaining()));
    if (ms < 100) throw Error('设备操作预算已用尽');
    return ms;
  }
  const begun = Date.now();
  const trace = join(folder, `mcp-${randomUUID()}.jsonl`);
  async function appium(method, route, body, timeout = 8000) {
    try { return await call(method, `/session/${session}${route}`, body, budget(timeout)); }
    catch (error) { if (['TimeoutError','AbortError'].includes(error.name)) onTimeout(); throw error; }
  }
  async function wda(path, body) {
    const response = await wdaFetch(`http://127.0.0.1:${wdaPort}${path}`, { method:body?'POST':'GET',redirect:'error',
      headers:body?{'Content-Type':'application/json'}:undefined,body:body?JSON.stringify(body):undefined,signal:AbortSignal.timeout(budget(7000)) }).catch(error=>{
      if (agentOnly && body) onTimeout();
      throw error;
    });
    const result = await response.json();
    if (!response.ok || result.value?.error) throw new Error(`WDA ${response.status} ${result.value?.error || '请求失败'}`);
    return result;
  }
  async function direct(path, body) {
    wdaId ??= (await wda('/status')).sessionId;
    if (!wdaId) throw new Error('WDA 会话已失效');
    return (await wda(`/session/${encodeURIComponent(wdaId)}${path}`, body)).value;
  }
  const assertApp = async () => {
    const active = (await wda('/wda/activeAppInfo')).value;
    if (active.bundleId !== bundleId) throw new Error('请先启动「学什么」或解除系统弹窗。当前前台不属于本次测试。');
  };
  const source = () => direct('/source');
  const web = (command, ...args) => appium('POST','/execute/sync',{script:webScript,
    args:[command,args[0]??null,args[1]??null,args[2]??null,isolatedRoot??null,agentOwned]},5500);
  const views = async () => (await appium('POST','/execute/sync',{script:'mobile: getContexts',args:[{waitForWebviewMs:0}]}))
    .filter(v=>v.id?.startsWith('WEBVIEW') && (!v.bundleId || v.bundleId === bundleId))
    .map(v=>({id:v.id,title:redact(v.title),url:cleanUrl(v.url)}));
  async function switchTo(id) {
    if (id !== native && !(await views()).some(v=>v.id===id)) throw new Error('WebView 已变化，请重新获取列表。');
    await appium('POST','/context',{ name:id });
    context=id;
    snapshot=undefined;
    return { context };
  }
  function progress(nodes) {
    const clocks=nodes.filter(n=>n.role==='StaticText' && /^\d{1,2}:\d{2}(?::\d{2})?$/.test(n.label)).sort((a,b)=>a.x-b.x);
    const seconds = t => t.split(':').reduce((total,v)=>total*60+Number(v),0);
    if (!nodes.some(n=>n.label==='播放速度') || clocks.length<2) return null;
    const currentSeconds=seconds(clocks[0].label), durationSeconds=seconds(clocks.at(-1).label);
    if (!durationSeconds || currentSeconds>durationSeconds) return null;
    playerSeen=true;
    return {currentSeconds,durationSeconds,ended:currentSeconds===durationSeconds};
  }
  async function playerProgress() {
    const xml=await source();
    const nodes=nativeElements(xml);
    const state=progress(nodes);
    if(state) return state;
    if (!playerSeen || nodes.some(n=>n.role==='Button'||n.role==='Cell') || /<XCUIElementType(?:Alert|Sheet)\b[^>]*visible="true"/.test(xml)) return null;
    const app=xml.match(/<XCUIElementTypeApplication\b[^>]+>/)?.[0];
    const w=Number(app?.match(/\bwidth="(\d+)"/)?.[1]);
    const h=Number(app?.match(/\bheight="(\d+)"/)?.[1]);
    if (!(w>h && h>0)) return null;
    snapshot=undefined;
    await direct('/wda/tap',{x:Math.round(w/2),y:Math.round(h/2)});
    await delay(250);
    return progress(nativeElements(await source()));
  }
  async function observe(surface, filter = '') {
    const tree = surface === native ? await source() : undefined;
    const protectedNative=agentOwned?null:(allowBusinessWrites?/<XCUIElementType(?:SecureTextField|Keyboard)\b[^>]*visible="true"/:/<XCUIElementType(?:SecureTextField|Alert|Sheet|Keyboard)\b[^>]*visible="true"/);
    const state = surface === native ? {page:native, nodes:nativeElements(tree,allowBusinessWrites,allowPaymentEntry,agentOwned),blocked:!!protectedNative && protectedNative.test(tree)} : await web('read');
    if (surface === native) {
      if (!progress(state.nodes) && state.nodes.some(n=>/专属探索|拍照上传|播放视频讲解/.test(n.label))) playerSeen=false;
    }
    const key = randomUUID().slice(0,12);
    snapshot={...state,key,surface};
    const elements=state.nodes.map((el,index)=>({id:`${key}.${index}`, role:el.role,label:redact(el.label),
      ...(agentOnly?{x:el.x,y:el.y,width:el.width,height:el.height}:{}),...(el.dialog?{dialog:true}:{}),...(el.context?{context:redact(el.context)}:{}),...(el.identifier?{identifier:el.identifier}:{}), clickable:el.clickable && (agentOwned || !sensitive.test(el.label) || agentOnly && !el.dialog && (orderTab(el.label)||commerceEntry(el.label) || allowBusinessWrites && actionPolicy(el,directGrants).allowed)),...(el.search?{search:true}:{})}))
      .filter(el=>!filter || el.label.includes(filter) || el.context?.includes(filter));
    const hints=agentOnly && tree?{
      hasWebView:/<XCUIElementTypeWebView\b[^>]*visible="true"/.test(tree),
      scrollable:/<XCUIElementType(?:ScrollView|Table|CollectionView)\b[^>]*visible="true"/.test(tree),
    }:{};
    const loading=state.loading || tree && /<XCUIElementTypeActivityIndicator\b[^>]*visible="true"/.test(tree);
    return {...hints,...(loading?{loading:true}:{}),surface,title:redact(state.title),page:state.page,blocked:state.blocked,total:elements.length,elements:agentOnly ? elements : elements.slice(0,100)};
  }
  async function perform(name, args) {
    if (name === 'launch_app') {
      snapshot=undefined;
      await switchTo(native);
      if (args.restart) {
        playerSeen=false;
        await appium('POST','/execute/sync',{script:'mobile: terminateApp',args:[{bundleId}]});
      }
      await appium('POST','/execute/sync',{script:'mobile: activateApp',args:[{bundleId}]},20000);
      await assertApp();
      return {foreground:bundleId};
    }
    await assertApp();
    if (name === 'get_screenshot') {
      const data=(await wda('/screenshot')).value;
      if (typeof data !== 'string' || !data.startsWith('iVBOR')) throw new Error('WDA 未返回 PNG');
      return { content:[{type:'image',mimeType:'image/png',data}] };
    }
    if (name === 'get_playback_progress') return (await playerProgress()) ?? {detected:false};
    if (name === 'get_webviews') return {context,webviews:await views()};
    if (name === 'switch_context') return switchTo(args.id);
    if (name === 'get_native_elements') return observe(native,args.filter);
    if (name === 'get_web_elements') {
      if (context === native) throw new Error('请先选择 WebView。');
      return observe(context,args.filter);
    }
    if (name === 'wait_for_element' || name === 'verify_step') {
      const end=Date.now()+(name==='verify_step'?0:args.timeoutMs??5000);
      const surface=args.native?native:context;
      do {
        const state=await observe(surface,args.text);
        const matches=state.elements.filter(el=>el.label.includes(args.text));
        if (matches.length) return {matched:true,elements:matches.slice(0,10)};
        if (Date.now()>=end) return {matched:false};
        await delay(300);
      } while (true);
    }
    if (name === 'scroll_page') {
      snapshot=undefined;
      if (context !== native) return web('scroll',args.direction);
      await direct('/wda/swipe',{direction:args.direction==='down'?'up':'down'});
      return {direction:args.direction};
    }
    const playerMayHaveMoved=name==='go_back' && playerSeen;
    const rejectBeforeTap=message=>playerMayHaveMoved?new Error(message):precheck(message);
    if(name === 'go_back') {
      if (playerSeen) await playerProgress();
      const state=await observe(native);
      const back=state.elements.filter(el=>el.clickable && el.role==='Button' && /^(返回|后退|Back|backBtn(?:\.png)?|icon.white.back(?:\.png)?|pc.back.icon(?:\.png)?)$/i.test(el.label));
      if(back.length!==1) throw rejectBeforeTap('未找到唯一返回按钮，请读取控件后选择。');
      args={id:back[0].id};
    }
    if (!['go_back','click_element','input_text'].includes(name)) throw new Error('未知设备操作');
    const view=snapshot;
    snapshot=undefined;
    const [key,num]=args.id.split('.');
    const index=Number(num);
    const el=view?.nodes[index];
    if (!el || view.key!==key || !Number.isInteger(index)) throw rejectBeforeTap('元素已失效，请重新观察页面。');
    const search=name==='input_text';
    if ((!agentOwned && sensitive.test(el.label) && !(agentOnly && !el.dialog && (orderTab(el.label)||commerceEntry(el.label) || allowBusinessWrites && actionPolicy(el,directGrants).allowed))) || (search ? !el.search : !el.clickable)) throw rejectBeforeTap('目标不可操作，请重新观察当前页面。');
    if (view.surface === native) {
      const tree=await source();
      if(agentOnly && !agentOwned && (allowBusinessWrites?/<XCUIElementType(?:SecureTextField|Keyboard)\b[^>]*visible="true"/:/<XCUIElementType(?:SecureTextField|Alert|Sheet|Keyboard)\b[^>]*visible="true"/).test(tree)) throw rejectBeforeTap('当前界面已切换至受保护状态');
      const fresh=nativeElements(tree,allowBusinessWrites,allowPaymentEntry,agentOwned);
      if (!fresh[index] || digest(fresh[index])!==digest(el)) throw rejectBeforeTap('控件已变化，请重新观察页面。');
      await direct('/wda/tap',{x:Math.round(el.x+el.width/2),y:Math.round(el.y+el.height/2)});
      if (name === 'input_text') {
        // Match Tapwright's focus settling window before sending WDA keys.
        await delay(150);
        const value=String(args.text??'');
        if (args.replace !== false && !fresh[index].role.includes('SecureTextField')) {
          const old=String(fresh[index].value??'');
          if (old) await direct('/wda/keys',{value:Array(old.length).fill('\b')});
        }
        if (value) await direct('/wda/keys',{value:[...value]});
        if (args.submit) await direct('/wda/keys',{value:['\n']});
      }
    } else {
      if(context!==view.surface) throw precheck('网页上下文已变化，请重新观察页面。');
      if(!await web(search?(agentOwned?'type':'search'):'click',{index,...(search?{text:args.text}:{})},view.page,JSON.stringify(el))) throw precheck('网页控件已变化，请重新观察页面。');
    }
    if (el.label==='播放视频讲解') playerSeen=true;
    if (name==='go_back') playerSeen=false;
    return {executed:name,role:el.role,label:redact(el.label),observeAgain:true};
  }
  const recorded = mcpSegments({ repo: caseRepo, perform, view: () => snapshot, context: () => context, views });
  async function invoke(name,args={}) {
    const started=Date.now();
    let result,failure;
    try { result=await recorded(name,args);return result; }
    catch(error){failure=error;throw error;}
    finally {
      const event={at:started-begun,tool:name,context:context===native?'native':'web',ok:!!result,ms:Date.now()-started,
        ...(failure?{failure:failure.code==='DEVICE_PRECHECK'?'precheck':'unknown'}:{}),
        ...(result?.segment?{segment:result.segment}:{}), ...(result?.executed?{role:result.role,label:result.label}:{}), ...(result?.matched!==undefined?{matched:result.matched}:{}), ...(result?.durationSeconds?{currentSeconds:result.currentSeconds,durationSeconds:result.durationSeconds}:{})};
      await mkdir(folder,{recursive:true});
      if (agentOnly) delete event.label;
      await appendFile(trace,JSON.stringify(event)+'\n',{mode:0o600});
    }
  }
  async function inspectTarget(target,direction,page) {
    if(!agentOnly || context===native)throw Error('未确认 WebView');
    await assertApp();
    snapshot=undefined;
    return appium('POST','/execute/sync',{script:`return (${webTarget.toString()})(...arguments);`,args:[target,direction??null,page??null]},5500);
  }
  // Host-only. The model has no direct transport for coordinate or JS execution.
  async function visual(op,...args){
    if(!agentOnly)throw Error('视觉操作需要独占会话');
    await assertApp();
    if(op==='tree')return source();
    if(op==='image'){
      const value=(await wda('/screenshot')).value;
      await assertApp();
      if(typeof value!=='string'||!value.startsWith('iVBOR'))throw Error('截图不可用');
      return Buffer.from(value,'base64');
    }
    if(op==='drag')return direct('/wda/dragfromtoforduration',args[0]);
    if(op==='nativeTap')return direct('/wda/tap',args[0]);
    if(!['read','click','scroll'].includes(op)||context===native)throw Error('无效视觉操作');
    return appium('POST','/execute/sync',{script:`return (${visualDOM.toString()})(...arguments)`,args:[isolatedRoot??null,op,...args]},7000);
  }
  return {invoke,trace,inspectTarget,visual};
}
