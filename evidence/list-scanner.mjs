import {setTimeout as delay} from 'node:timers/promises';

// The adapter supplies ordered landmarks. A record may only be attached to a
// landmark when ALL of its fields were read together in that viewport.
function overlap(previous,next){
  const candidates=[];
  for(let n=1;n<=Math.min(previous.length,next.length);n++){
    const tail=previous.slice(-n);
    const shift=tail[0].y-next[0].y;
    if(shift < -2 || !tail.every((a,i)=>a.key===next[i].key && Math.abs(a.y-next[i].y-shift)<=3))continue;
    candidates.push(n);
  }
  return candidates.length===1?candidates[0]:0;
}

// Only the in-memory snapshot contains the actual objects. Neither raw frames
// nor landmark strings are returned to the planner or persisted in the report.
export async function scanList({device,extract,stopWhen,rewind=false,maxMoves=36,timeoutMs=60000,settleMs=150,now=Date.now}){
  const start=now(),trail=[];
  let moves=0,views=0,origin;
  const items=marks=>marks.flatMap(a=>a.item?[a.item]:[]);
  const finish=(reason,complete=false,marks=trail)=>({complete,reason,moves,views,rows:items(marks)});
  // A positive search is independent of list boundaries. Only count multiple
  // views together when their overlap is unique. Never call a partial list complete.
  const found=marks=>stopWhen && stopWhen(items(marks));
  async function stable(){
    let last;
    for(let read=0;read<5 && now()-start<timeoutMs;read++){
      if(read)await delay(settleMs);
      const frame=await device.capture();
      const parsed=frame && extract(frame);
      if(!parsed || parsed.loading){last=undefined;continue;}
      const view={...frame.web?.listBounds,...parsed};
      origin??=frame.page;
      if(frame.page!==origin || !view.marks?.length || view.marks.some(a=>!a.key||!Number.isFinite(a.y)))return;
      if(found(view.marks)){views++;return {hit:finish('target-found',false,view.marks)};}
      const signature=JSON.stringify([view.marks,view.top,view.bottom,view.atStart,view.atEnd,view.offset]);
      if(signature===last){views++;return {...view,signature,state:frame.state,scrollable:frame.scrollable};}
      last=signature;
    }
  }
  let current=await stable();
  if(!current)return finish('unstable');
  if(current.hit)return current.hit;
  async function move(direction){
    if(!current.scrollable || moves>=maxMoves || now()-start>=timeoutMs)return;
    moves++;
    if(!await device.scroll(current.state,direction))return;
    return stable();
  }
  // Baselines start at the top. A target search starts here and rewinds only
  // on a retry, checking every observed screen even during the rewind.
  while((!stopWhen || rewind) && current.atStart!==true){
    const next=await move('up');
    if(!next)return finish('start-unconfirmed');
    if(next.hit)return next.hit;
    const unchanged=next.signature===current.signature;
    current=next;
    if(unchanged && current.atStart===undefined && current.top)break;
    if(unchanged && current.atStart!==true)return finish('start-unconfirmed');
  }
  if(!stopWhen && !current.top)return finish('partial-start');
  trail.push(...current.marks);
  let still=0;
  while(current.atEnd!==true){
    const next=await move('down');
    if(!next)return finish('end-unconfirmed');
    if(next.hit)return next.hit;
    if(next.signature===current.signature){
      current=next;
      if(stopWhen)return finish('target-not-seen');
      if(++still<2)continue;
      // An idle, failed or blocked drag by itself is NOT an end marker.
      if(current.atEnd===undefined && current.bottom && current.endGeometry)break;
      return finish('end-unconfirmed');
    }
    still=0;
    const n=overlap(current.marks,next.marks);
    if(!n && stopWhen){
      // A gap invalidates accumulated counts, but a later viewport can still
      // prove the target independently (e.g. the previous screen was clipped).
      trail.splice(0,trail.length,...next.marks);
      current=next;
      continue;
    }
    if(!n)return finish('ambiguous-overlap');
    for(let i=0;i<n;i++){
      const prior=trail[trail.length-n+i],incoming=next.marks[i];
      // Keep a whole observation over an edge clip of the same anchor. Never
      // combine fields from different frames to manufacture a complete card.
      if(prior.item && incoming.item && !!prior.clipped!==!!incoming.clipped){
        if(prior.clipped)trail[trail.length-n+i]=incoming;
        continue;
      }
      if(prior.item && incoming.item && JSON.stringify(prior.item)!==JSON.stringify(incoming.item))return finish('changed-item');
      if(!prior.item && incoming.item)trail[trail.length-n+i]=incoming;
    }
    trail.push(...next.marks.slice(n));
    if(found(trail))return finish('target-found');
    current=next;
  }
  if(stopWhen)return finish('target-not-seen');
  if(!current.bottom || trail.some(a=>a.required && !a.item))return finish('partial-card');
  return finish('complete',true);
}
