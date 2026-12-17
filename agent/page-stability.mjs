import {setTimeout as delay} from 'node:timers/promises';
import {createHash} from 'node:crypto';

const hash=value=>createHash('sha256').update(value).digest('hex').slice(0,20);
export const unstable=surface=>Object.assign(Error(`${surface} 页面在等待期限内未稳定，未执行下一步`),{code:'UI_UNSTABLE'});

// Read-only probes only. Measure wall time even while the script clock is paused.
export async function stableRead(read,{key,timeout=15000,interval=300,clock=()=>performance.now(),sleep=delay,
  samples=2,report=()=>{},surface='UI'}={}){
  const start=clock(),end=start+timeout;
  let prior,streak=0,attempts=0;
  do{
    const value=await read(Math.max(1,Math.floor(end-clock())));
    attempts++;
    const fingerprint=key(value);
    if(clock()>=end)break;
    streak=fingerprint==null?0:fingerprint===prior?streak+1:1;
    prior=fingerprint;
    if(streak>=samples){
      report({surface,status:'stable',attempts,ms:Math.round(clock()-start)});
      return value;
    }
    await sleep(Math.min(interval,Math.max(0,end-clock())));
  }while(clock()<end);
  report({surface,status:'timeout',attempts,ms:Math.round(clock()-start)});
  throw unstable(surface);
}

// Executed in the current WebView. Only a short structural key is returned, never DOM text.
export function webReadiness(){
  if(document.visibilityState==='hidden')return {hidden:true};
  const visible=el=>{
    const r=el.getBoundingClientRect(),s=getComputedStyle(el);
    return r.width>0 && r.height>0 && r.bottom>0 && r.right>0 && r.top<innerHeight && r.left<innerWidth &&
      s.display!=='none' && s.visibility!=='hidden' && s.opacity!=='0';
  };
  if(!document.body || document.readyState==='loading')return {loading:true};
  const modal=[...document.querySelectorAll('dialog[open],[role=dialog],[aria-modal=true],.van-dialog,.van-popup')].find(visible);
  const notice=!modal && [...document.querySelectorAll('.bx-confirm-dialog,.purchase-type-popup,.van-toast')].some(visible);
  const root=modal??document.body;
  // Toast overlays can also be role=dialog. Their disappearance is normal UI
  // progress, independent of whether the business operation was successful.
  const transient=modal && !modal.querySelector('button,a,input,[role=button]') &&
    (modal.matches('.van-toast,[class*="toast" i],[role=status]') || modal.querySelector('.van-toast,[class*="toast" i]'));
  if(transient)return {loading:true,toast:true};
  const loading=[...root.querySelectorAll('[aria-busy=true],[class*="skeleton" i],.van-loading,.loading-mask,.loading-overlay,[data-loading=true],[role=progressbar]:not([aria-valuenow])')].some(visible);
  if(loading)return {loading:true};
  const text=(root.innerText||'').trim().replace(/\d+:\d+(?::\d+)?|\d+分\d+秒|\d+秒后/g,'#').slice(0,1600);
  if(/^(?:加载中|正在加载|Loading)[.。…]*$/i.test(text))return {loading:true};
  if(!text && !root.querySelector('button,input,video,canvas,svg,img,[role=button]'))return {loading:true};
  const markers=[...root.querySelectorAll('h1,h2,button,[role=button],article')].slice(0,32).filter(visible).map(el=>{
    const r=el.getBoundingClientRect();return [el.tagName,el.disabled,Math.round(r.x),Math.round(r.y),Math.round(r.width),Math.round(r.height)];
  });
  const input=JSON.stringify([location.pathname,!!modal,root.scrollHeight,markers,text]);
  let key=2166136261;
  for(let i=0;i<input.length;i++)key=Math.imul(key^input.charCodeAt(i),16777619);
  return {key:String(key>>>0),modal:!!modal,...(notice?{notice:true}:{})};
}
export function nativeReadiness(xml){
  if(typeof xml!=='string')return;
  const tags=xml.match(/<XCUIElementType\w+\b[^>]*\bvisible="true"[^>]*>/g)??[];
  const dialog=tags.some(tag=>/^<XCUIElementType(?:Alert|Sheet)\b/.test(tag));
  if(!dialog && tags.some(tag=>/^<XCUIElementTypeActivityIndicator\b/.test(tag) ||
    /(?:label|name)="(?:加载中|正在加载|Loading)[.。…]*"/i.test(tag)))return;
  const content=tags.filter(tag=>/^<XCUIElementType(?:StaticText|Button|Link|NavigationBar|Cell|WebView|Table|TextField|SecureTextField|Alert|Sheet|Image|CollectionView)\b/.test(tag));
  if(!content.length)return;
  return hash(content.slice(0,100).map(tag=>tag.replace(/\d+:\d+(?::\d+)?|\d+分\d+秒|\d+秒后/g,'#').replace(/\b(?:uid|index|value)="[^"]*"/g,'')).join(''));
}

// Wrap only a script explicitly declared as a read. Never resubmit a tap, JS mutation or form.
export function guardedQuery(body){
  return {...body,script:`const __ready=(${webReadiness.toString()})();
    if(__ready.loading || __ready.hidden)return {__ready};
    return {__ready,value:(function(){${body.script}\n}).apply(null,arguments)};`};
}
export function pageStability({report,clock,sleep,onToast=()=>{},onModal=()=>{},onNativeDialog=()=>{}}={}){
  let lastWeb,transition=true,modalContext;
  const options={report,clock,sleep};
  return {
    invalidate(){transition=true;lastWeb=undefined;modalContext=undefined;},
    modal:context=>!!context && context===modalContext,
    async web(read,context,timeout){
      modalContext=undefined;
      const first=await read();
      if(!first?.__ready)return first;
      const observe=async row=>{
        if(row?.__ready?.toast)await onToast();
        else if(row?.__ready?.modal || row?.__ready?.notice)await onModal(row.__ready.key);
        return row;
      };
      await observe(first);
      if(first.__ready.hidden)throw Object.assign(Error('WebView 已隐藏，需重新定位'),{webdriverError:'no such window'});
      const key=row=>{
        if(row?.__ready?.hidden)throw Object.assign(Error('WebView 已隐藏，需重新定位'),{webdriverError:'no such window'});
        return row?.__ready?.loading?undefined:row?.__ready?.key;
      };
      if(!transition && key(first)!=null && lastWeb===context+':'+key(first)){
        if(first.__ready.modal)modalContext=context;
        return first.value;
      }
      let sample=first;
      const current=await stableRead(async()=>{if(sample){const s=sample;sample=null;return s;}return observe(await read());},
        {...options,surface:'H5',timeout,interval:250,key});
      lastWeb=context+':'+key(current);transition=false;
      if(current.__ready.modal)modalContext=context;
      return current.value;
    },
    async native(read,timeout){
      const sample=async()=>{
        const tree=await read();
        if(typeof tree==='string' && /<XCUIElementType(?:Alert|Sheet)\b[^>]*visible="true"/.test(tree))await onNativeDialog();
        return tree;
      };
      const first=await sample();
      if(typeof first!=='string'||!first.includes('XCUIElementTypeApplication')||nativeReadiness(first))return first;
      return stableRead(sample,{...options,surface:'原生',timeout,key:nativeReadiness});
    },
    confirm(read,key,timeout=15000){return stableRead(sample,{...options,surface:'断言',timeout,key});},
  };
}
