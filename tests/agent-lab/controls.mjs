import {digest} from '../../agent/device.mjs';
import {redact} from '../../ios-mcp-device.mjs';

// Independent effect boundary. No next-step policy or product selectors.
export function permission(el,surface){
  const s=el.label.replace(/\s/g,'');
  if(!s||el.disabled||/订单支付|立即付|立即支|去支付|确认支付|立刻|提交|报名|删除|退课|清空|注销|登录|支付密码|密码|保存|修改|分享|邀请|领取|兑换|续费|签约|签订|绑定|授权|购买|充值|协议详情|客服|\d{7}/.test(s))return;
  if(/^(微信支付(?:推荐)?|支付宝支付)$/.test(s) && surface==='web' && el.choice)return 'channel';
  if(/支付|付款|扣款|退款|下单/.test(s))return;
  if(/^(添加选课单|加入选课单|添加至选课单)$/.test(s) && surface==='web')return 'add';
  if(/^去结算(?:[（(]?\d+[）)]?)?$/.test(s) && surface==='web')return 'checkout';
  if(el.check && surface==='web')return 'toggle';
  if(/^(返回|后退|关闭|取消|选课|首页|全部课程|去选课|课程列表|购物车|选课单|查看全部|我知道了|稍后再说|更多|全部|选课首页|首页购物车|home_?shop_?icon|back(Btn)?|icon[._ ]back|查看优惠券|优惠券|优惠方案|收货地址|选择地址|返回上一页|查看详情|查看课程|已选课程)(?:\d+)?$/i.test(s))return 'navigate';
  if(el.card && surface==='web')return 'navigate';
}
export const signature=el=>digest([el.role,el.label,el.x,el.y,el.w,el.h,el.selected,el.disabled]);
export function targetFor(action,rows){
  if(/^tap:\d+$/.test(action))return rows[Number(action.slice(4))];
  const point=action.match(/^point:(\d{1,4}):(\d{1,4})$/);
  if(!point)return;
  const x=+point[1],y=+point[2];
  const hits=rows.filter(e=>e.effect && x>=e.x && x<e.x+e.w && y>=e.y && y<e.y+e.h);
  if(hits.length===1)return hits[0];
}
export const clean=text=>redact(text).replace(/\d{5,}|\d{3}[* •-]{2,}\d*|.*(?:手机号|联系人|收货人|小区|单元|号楼|班主任|老师|密码|验证码).*/g,'[隐藏]').slice(0,60);
// Generic DOM accessibility snapshot. Postconditions below are checked locally,
// never used to pick a route, generate actions or supply a sequence to the model.
export function dom(command,index,key){
  if(document.visibilityState==='hidden')return null;
  const normalize=t=>(t||'').trim().replace(/\s+/g,' ');
  const visible=e=>{const r=e.getBoundingClientRect(),s=getComputedStyle(e);return r.width>0&&r.height>0&&s.display!=='none'&&s.visibility!=='hidden';};
  const text=e=>normalize(e.getAttribute('aria-label')||e.innerText||e.title||e.querySelector('img')?.alt);
  const nodes=[...document.querySelectorAll('button,a,input[type=checkbox],[role=checkbox],[role=radio],[role=button],label,article,[aria-checked],[tabindex="0"]')].filter(visible);
  const rows=nodes.map((e,i)=>{
    const r=e.getBoundingClientRect(),cx=r.x+r.width/2,cy=r.y+r.height/2;
    const hit=document.elementFromPoint(cx,cy);
    const role=e.getAttribute('role')||e.tagName.toLowerCase();
    const check=e.matches('[role=checkbox],[aria-checked],input[type=checkbox]')||!!e.querySelector('input[type=checkbox]');
    const label=text(e)||(check?'复选框':'');
    const selected=e.checked||e.querySelector('input:checked')!=null||e.getAttribute('aria-checked')==='true'||e.getAttribute('aria-selected')==='true'||/(--active|is-selected|is-checked)/.test(e.className);
    return {i,label,role,selected,check,card:role==='article',choice:e.matches('button,[role=radio]')&&!!e.parentElement?.querySelector('button,[role=radio]'),disabled:!!e.disabled||e.matches('[aria-disabled=true]'),
      onScreen:!!hit&&e.contains(hit),x:Math.round(r.x*1000/innerWidth),y:Math.round(r.y*1000/innerHeight),w:Math.round(r.width*1000/innerWidth),h:Math.round(r.height*1000/innerHeight)};
  });
  if(command==='tap'){
    const row=rows[index];
    if(!row?.onScreen||row.disabled||JSON.stringify(row)!==key||nodes[index].matches('button[type=submit],a[href^="http"],a[target]'))return false;
    nodes[index].click();return true;
  }
  if(['up','down','left','right'].includes(command)){
    const vertical=['up','down'].includes(command);
    const choices=[...document.querySelectorAll('main,section,div,ul')].filter(e=>visible(e) && (vertical?e.scrollHeight>e.clientHeight+4&&/auto|scroll/.test(getComputedStyle(e).overflowY):e.scrollWidth>e.clientWidth+4&&/auto|scroll/.test(getComputedStyle(e).overflowX)));
    const container=choices.sort((a,b)=>b.clientHeight*b.clientWidth-a.clientHeight*a.clientWidth)[0]||document.scrollingElement;
    const axis=vertical?'scrollTop':'scrollLeft',before=container[axis];
    container[axis]+=Math.round((vertical?container.clientHeight:container.clientWidth)*.55)*(['up','left'].includes(command)?-1:1);
    return before!==container[axis];
  }
  const pay=rows.find(e=>/^(立即支付|立即付款|确认支付)/.test(e.label));
  const channel=rows.find(e=>/^(微信支付|支付宝支付)/.test(e.label)&&e.selected);
  const agreed=rows.some(e=>e.check&&e.selected&&/同意|协议/.test(e.label));
  const features={address:/地址/.test(document.body.innerText),coupon:/优惠券/.test(document.body.innerText),plans:/优惠方案/.test(document.body.innerText),
    available:rows.filter(e=>!e.disabled&&/^(微信支付|支付宝支付)/.test(e.label)).map(e=>e.label.startsWith('微信')?'wechat':'alipay')};
  return {rows,features,channelVisible:!!channel?.onScreen,page:location.pathname,viewport:[innerWidth,innerHeight],flags:{order:!!pay&&/确认订单|结算明细/.test(document.body.innerText),positive:/[¥￥]\s*[\d,.]*[1-9]/.test(pay?.label||''),enabled:!!pay&&!pay.disabled,channel:!!channel,agreed}};
}

// A saved path is a suggestion. It cannot grant permission or supply a stale ID.
export function hintFor(frame,prior){
  for(const event of prior){
    if(event.surface!==frame.surface || !['navigate','checkout','toggle','channel'].includes(event.effect))continue;
    const matches=frame.rows.map((r,id)=>({r,id})).filter(({r})=>r.effect===event.effect&&signature(r)===event.target);
    if(matches.length===1)return {effect:event.effect,id:matches[0].id};
  }
}
