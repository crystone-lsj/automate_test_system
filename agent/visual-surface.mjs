// This function runs in the selected WebView. Recompute the exact hit target
// and validate its attributes in the same DOM evaluation that dispatches it.
export function visualDOM(rootId,op,expected,index,point,gesture){
  const root=rootId?document.getElementById(rootId):document;
  if(!root || document.visibilityState==='hidden' || !innerWidth || !innerHeight)return null;
  const visible=el=>{
    const r=el.getBoundingClientRect(),s=getComputedStyle(el);
    return r.width>0 && r.height>0 && r.right>0 && r.bottom>0 && r.top<innerHeight && r.left<innerWidth && s.visibility!=='hidden' && s.display!=='none' && s.opacity!=='0';
  };
  const modal='dialog[open],[role=dialog],[aria-modal=true],.van-dialog,.van-popup';
  const dialogs=[...root.querySelectorAll(modal)].filter(visible);
  if([...root.querySelectorAll('input[type=password],input[autocomplete=one-time-code],video')].some(visible))return {blocked:true};
  const selector='button,a,[role=button],[role=radio],[role=tab],[role=link],[tabindex="0"],summary,article';
  const all=[...root.querySelectorAll(selector)].filter(el=>visible(el)&&(!dialogs.length||el.closest(modal)));
  const rows=all.map(el=>{
    const r=el.getBoundingClientRect();
    const role=el.getAttribute('role')||el.tagName.toLowerCase();
    const label=(el.getAttribute('aria-label')||el.title||el.innerText||el.querySelector('img')?.alt||'').trim().replace(/\s+/g,' ');
    const hit=document.elementFromPoint(r.left+r.width/2,r.top+r.height/2);
    const link=el.closest('a');
    const forbidden=!!(el.disabled||el.matches('[aria-disabled=true],[type=submit],[type=reset]')||el.closest('form') ||
      link && (link.origin!==location.origin||!/^https?:$/.test(link.protocol)||link.target==='_blank'));
    // Only the channel selector (never the submit button) has a choice grant.
    const channel=el.matches('button.order-pay-method[type=button]') && el.closest('.order-pay-methods') &&
      el.querySelector('strong')?.textContent?.trim();
    return {role,channel:channel||null,label:label.slice(0,110),context:(el.innerText||'').trim().slice(0,110),dialog:!!el.closest(modal),
      selected:el.matches('[aria-checked=true],[aria-selected=true]'),clickable:!forbidden && label.length<=110 && !!hit && hit.closest(selector)===el,
      x:r.x,y:r.y,width:r.width,height:r.height};
  });
  const privateBoxes=[...root.querySelectorAll('input:not([type=button]),textarea,[contenteditable=true],iframe')].filter(visible).map(el=>{
    const r=el.getBoundingClientRect();return [r.x,r.y,r.width,r.height];
  });
  const loading=[...root.querySelectorAll('[aria-busy="true"],[role="progressbar"]:not([aria-valuenow]),.van-loading,.van-skeleton,.loading-mask,.loading-overlay,[data-loading=true],[class*="skeleton" i]')].some(visible);
  const offsets=[];
  let listBounds;
  for(let el=document.elementFromPoint(innerWidth/2,innerHeight/2);el && root.contains(el);el=el.parentElement){
    if(el.scrollHeight>el.clientHeight+2 || el.scrollWidth>el.clientWidth+2)
      offsets.push([el.scrollLeft,el.scrollTop,el.scrollWidth,el.scrollHeight]);
    if(!listBounds && el.scrollHeight>el.clientHeight+2 &&
      (el===document.scrollingElement || /scroll|auto/.test(getComputedStyle(el).overflowY)))
      listBounds={offset:el.scrollTop,atStart:el.scrollTop<=1,atEnd:el.scrollTop+el.clientHeight>=el.scrollHeight-1};
    if(el===root)break;
  }
  if(!listBounds && document.scrollingElement && document.scrollingElement.scrollHeight<=innerHeight+1)
    listBounds={offset:0,atStart:true,atEnd:true};
  const dialog=dialogs.length===1?dialogs[0]:null;
  const notice=dialog && !dialog.querySelector('input,textarea,select,form,iframe,a,[contenteditable=true]') &&
    dialog.querySelectorAll('button,[role=button]').length===1 && rows.length===1 && rows[0].clickable && rows[0].role==='button'
    ?(dialog.innerText||'').trim().replace(/\s+/g,''):undefined;
  const frame={notice,offsets,listBounds,loading,privateBoxes,page:location.pathname,heading:root.querySelector('h1,h2,[role=heading]')?.textContent?.slice(0,64),width:innerWidth,height:innerHeight,rows,modal:!!dialogs.length,
    scroll:[scrollX,scrollY],isolated:!!rootId};
  const key=JSON.stringify(frame);
  if(op==='read')return {...frame,key};
  if(key!==expected)return false;
  const hit=document.elementFromPoint(...point);
  if(!hit||!root.contains(hit))return false;
  if(op==='click'){
    if(!rows[index]?.clickable || hit.closest(selector)!==all[index])return false;
    all[index].click();return true;
  }
  if(op!=='scroll'||dialogs.length)return false;
  const [axis,delta]=gesture;
  for(let el=hit;el;el=el.parentElement){
    const vertical=axis==='scrollTop';
    const overflow=vertical?getComputedStyle(el).overflowY:getComputedStyle(el).overflowX;
    if((el===document.scrollingElement||/scroll|auto/.test(overflow)) &&
      (vertical?el.scrollHeight-el.clientHeight:el.scrollWidth-el.clientWidth)>2){
      const before=el[axis];
      const maximum=vertical?el.scrollHeight-el.clientHeight:el.scrollWidth-el.clientWidth;
      if((delta>0 && before>=maximum-1)||(delta<0 && before<=1))return false;
      el[axis]=before+delta;
      return true;
    }
    if(el===root)break;
  }
  return false;
}
