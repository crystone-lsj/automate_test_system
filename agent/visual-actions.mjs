// Absolute frame coordinates in thousandths. A crop does not change the input
// coordinate system. All other action names are exact, frame-bound capabilities.
export function visualCommand(action) {
  if(typeof action!=='string' || action.length>64)return;
  const [op,...args]=action.split(':');
  const direction=op==='swipe'?args.shift():undefined;
  if(op==='swipe' && !['up','down','left','right'].includes(direction))return;
  if(!['point','crop','swipe'].includes(op) || args.length!==(op==='point'?2:4) || !args.every(v=>/^\d{1,4}$/.test(v)))return;
  const [x,y,w,h]=args.map(Number);
  if(x>=1000||y>=1000)return;
  if(op!=='point' && (w<40||h<40||x+w>1000||y+h>1000))return;
  return {op,x,y,w,h,direction};
}
export function acceptsAction(summary,action){
  if(summary.actions.includes(action))return true;
  const command=visualCommand(action);
  return Boolean(command && ['plan','incident'].includes(summary.phase) && summary.screen?.capabilities?.includes(command.op));
}
export const inside=([x,y,w,h],px,py)=>px>=x&&py>=y&&px<x+w&&py<y+h;
export function resolvePoint(rows,x,y){
  const hits=rows.filter(r=>inside(r.rect,x,y));
  if(hits.length!==1 || !hits[0].effect)return;
  return hits[0];
}
export function swipePath({x,y,w,h,direction}){
  const horizontal=['left','right'].includes(direction);
  const reverse=direction==='down'||direction==='right';
  const position=t=>[Math.round(x+w*(horizontal?t:.5)),Math.round(y+h*(horizontal ? .5 : t))];
  return [position(reverse ? .8 : .2),position(reverse ? .2 : .8)];
}
