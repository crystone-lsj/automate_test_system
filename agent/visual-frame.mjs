import {nativeElements,redact} from '../ios-mcp-device.mjs';
import {actionPolicy} from './action-policy.mjs';
import {digest} from './device.mjs';
import {inside,resolvePoint,swipePath,visualCommand} from './visual-actions.mjs';
import {privateLine,protectedText} from './visual-image.mjs';

const native='NATIVE_APP';
const back=/^(返回|上一步|后退|back|backBtn(?:\.png)?|icon[._ ](?:white[._ ])?back(?:\.png)?|pc.back.icon(?:\.png)?)$/i;
const dismiss=/^(关闭|取消|稍后再说|跳过|我知道了|知道了|收起说明|close|cancel)$/i;
const navigation=/^(查看|浏览|进入|打开|展开|更多|前往|去选课|全部课程|购物车|选课单|选课|我的订单|待付款|学习|下一页|上一页|详情|首页|我的$|home[ _]shop[ _]icon)/i;
const box=tag=>['x','y','width','height'].map(k=>Number(tag?.match(new RegExp(`\\b${k}="(-?[\\d.]+)"`))?.[1]));
const fits=b=>b.every(Number.isFinite)&&b[2]>0&&b[3]>0;
function effect(row,choices){
  if(!row.clickable||privateLine(row.label)||privateLine(row.context??''))return;
  if(row.channel && row.role==='button' && !row.dialog && /^(微信支付|支付宝支付)$/.test(row.channel) &&
    [row.label,row.context].every(s=>[row.channel,row.channel+'推荐'].includes(s?.replace(/\s/g,'')))){
    return choices.includes(row.channel)?'select':undefined;
  }
  const policy=actionPolicy({...row,context:row.context===row.label?'':row.context},choices);
  if(!policy.allowed)return;
  if(policy.level===2)return 'select';
  if(back.test(row.label))return 'back';
  if(dismiss.test(row.label))return 'dismiss';
  if(!row.dialog && (navigation.test(row.label) || ['a','Link','link','tab','Tab','summary','Button','button','Cell','article','course-card'].includes(row.role)))return 'navigate';
}
export function composeFrame(tree,web,viewId,choices=[]){
  const size=box(tree.match(/<XCUIElementTypeApplication\b[^>]*>/)?.[0]);
  if(!fits(size)||/<XCUIElementType(?:Alert|Sheet|SecureTextField|Keyboard)\b[^>]*visible="true"/.test(tree))return;
  const [, ,width,height]=size;
  const nativeRows=nativeElements(tree);
  if(nativeRows.some(e=>protectedText(e.label))||web?.blocked||web?.rows.some(e=>protectedText(e.label)))return;
  const bounds=[...tree.matchAll(/<XCUIElementTypeWebView\b[^>]*visible="true"[^>]*>/g)].map(m=>box(m[0])).filter(fits);
  const boxes=bounds.filter((b,i)=>bounds.findIndex(other=>other.every((v,j)=>Math.abs(v-b[j])<2))===i);
  if(boxes.length>1 || (boxes.length && !web))return;
  const frame=web?(boxes[0]??(web.isolated?size:null)):null;
  if(web && !frame)return;
  const rows=[],mask=[];
  function add(row,source,index,[x,y,w,h]){
    const rect=[x/width,y/height,w/width,h/height].map(v=>Math.round(v*1000));
    if(!fits(rect))return;
    if(privateLine(row.label)||privateLine(row.context??''))mask.push([0,y/height,1,h/height]);
    const allowed=effect(row,choices);
    rows.push({source,index,role:row.role,rect,label:row.label,effect:allowed,selected:row.selected});
  }
  for(const [i,row] of nativeRows.entries()){
    if(privateLine(row.label))mask.push([0,row.y/height,1,row.height/height]);
    if(frame && inside(frame,row.x+row.width/2,row.y+row.height/2))continue;
    if(web?.modal || web?.isolated)continue;
    if(['Button','Link','Tab','Cell','Image'].includes(row.role))add(row,'native',i,[row.x,row.y,row.width,row.height]);
  }
  if(web){
    const [x,y,w,h]=frame;
    for(const [left,top,rw,rh] of web.privateBoxes??[])
      mask.push([(x+left*w/web.width)/width,(y+top*h/web.height)/height,rw*w/web.width/width,rh*h/web.height/height]);
    web.rows.forEach((r,i)=>add(r,'web',i,[x+r.x*w/web.width,y+r.y*h/web.height,r.width*w/web.width,r.height*h/web.height]));
  }
  const surface=!web?'native':rows.some(r=>r.source==='native')||frame[3]<height*.9?'mixed':'web';
  const page=digest([surface,viewId,web?.page,web?.heading,nativeRows.filter(r=>r.role==='NavigationBar').map(r=>r.label)]);
  // Stable for a push/pop that recreates a WebView, distinct for native pages
  // with identical titles. Never export raw headings, URLs or view handles.
  const state=digest([surface,web?.page,web?.heading,web?.modal,web?.scroll,
    nativeRows.filter(r=>r.role==='NavigationBar').map(r=>r.label),
    rows.map(r=>[r.source,r.role,r.label,r.effect,r.selected,r.rect])]);
  const signature=digest([page,size,frame,web?.key,rows,web?null:nativeRows.map(r=>[r.label,r.x,r.y,r.width,r.height])]);
  const controls=rows.slice(0,90).map((r,id)=>({id,source:r.source,role:r.role,rect:r.rect,selected:r.selected,
    label:r.effect && !privateLine(r.label)?redact(r.label).slice(0,36):undefined,allowed:r.effect??false}));
  const loading=web?.loading===true || nativeRows.some(row=>/^(加载中|正在加载|Loading)[.。…]*$/i.test(row.label)) ||
    /<XCUIElementTypeActivityIndicator\b[^>]*visible="true"/.test(tree);
  return {surface,width,height,page,state,loading,frame,signature,controls,rows,mask,web,viewId,tree};
}

// Acquire the foreground DOM only. Never leave the script in a different context.
export async function withFrame(api,initial,choices,run){
  const tree=await api.visual('tree');
  const embedded=/<XCUIElementTypeWebView\b[^>]*visible="true"/.test(tree);
  let web,id,current=initial;
  const select=async name=>{if(current!==name){await api.invoke('switch_context',{id:name});current=name;}};
  try{
    if(embedded || initial!==native){
      const views=(await api.invoke('get_webviews')).webviews;
      const candidates=views.filter(v=>v.id===initial || initial===native);
      for(const v of candidates){
        await select(v.id);
        const data=await api.visual('read');
        if(!data)continue;
        if(web||data.blocked)return;
        web=data;id=v.id;
      }
      if(!web)return;
      await select(id);
    }
    const frame=composeFrame(tree,web,id,choices);
    if(frame)return await run(frame);
  }finally{
    try{await select(initial);}
    catch(cause){throw Object.assign(Error('视觉观察后未能恢复原始上下文',{cause}),{code:'RESTORE_FAILED'});}
  }
}

export async function applyVisual(api,frame,action){
  const {rows,web,width,height,frame:box,tree}=frame;
  const command=visualCommand(action);
  const toWeb=(x,y)=>[(x*width/1000-box[0])*web.width/box[2],(y*height/1000-box[1])*web.height/box[3]];
  if(command?.op==='swipe'){
    if(web?.modal)return false;
    const [from,to]=swipePath(command);
    if(web){
      const a=toWeb(...from),b=toWeb(...to);
      if(![a,b].every(([x,y])=>x>=0&&y>=0&&x<web.width&&y<web.height))return false;
      const vertical=from[0]===to[0];
      return api.visual('scroll',web.key,null,[(a[0]+b[0])/2,(a[1]+b[1])/2],
        vertical?['scrollTop',a[1]-b[1]]:['scrollLeft',a[0]-b[0]]);
    }
    if(!/<XCUIElementType(?:ScrollView|Table|CollectionView)\b[^>]*visible="true"/.test(tree) ||
       [from,to].some(([x,y])=>x<45||x>955||y<60||y>940))return false;
    await api.visual('drag',{fromX:from[0]*width/1000,fromY:from[1]*height/1000,toX:to[0]*width/1000,toY:to[1]*height/1000,duration:.35});return true;
  }
  const row=command?.op==='point'?resolvePoint(rows,command.x,command.y):/^tap:\d+$/.test(action)?rows[Number(action.slice(4))]:undefined;
  if(!row?.effect)return false;
  const [left,top,w,h]=row.rect,x=command?.x??left+w/2,y=command?.y??top+h/2;
  if(x<0||x>=1000||y<0||y>=1000)return false;
  if(row.source==='web')return api.visual('click',web.key,row.index,toWeb(x,y));
  if(box && inside(box,x*width/1000,y*height/1000))return false;
  if(resolvePoint(rows,x,y)!==row)return false;
  await api.visual('nativeTap',{x:Math.round(x*width/1000),y:Math.round(y*height/1000)});return true;
}
