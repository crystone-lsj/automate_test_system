// Observe existing runner events, never poll WDA or call a model on the happy path.
const code=value=>typeof value==='string' && /^[a-zA-Z][a-zA-Z0-9_.:-]{0,79}$/.test(value) && !/\d{6}/.test(value)?value:undefined;
const codes=xs=>(xs??[]).map(code).filter(Boolean).slice(-12);
// Keep only script-owned operation metadata. Never serialize closures, fixtures or element IDs.
function operation(step){
  if(!code(step?.action))return;
  const instruction=typeof step.instruction==='string' && /^[\p{Script=Han} ，、。→「」]{1,100}$/u.test(step.instruction)?step.instruction:undefined;
  return {action:step.action,expected:code(step.expect),barrier:!!step.barrier,...(instruction?{instruction}:{})};
}
export function runMonitor(){
  const events=[],stack=[];
  let completed=[],remaining=[],observations={},commands=0;
  function record(event){events.push(event);if(events.length>40)events.shift();}
  return {
    page({pageId,stepId,phase,intent}){record({type:'page',page:code(pageId),step:code(stepId),phase:code(phase),intent:code(intent)});},
    command(method,route,elapsed,failed){
      const action=/\/(click|clear|value|source|elements|contexts|context|displayed|enabled)$/.exec(route)?.[1]??(method==='GET'?'read':'operation');
      commands++;record({type:'command',action,ms:Math.round(elapsed),failed});
    },
    start(step){
      const item={...operation(step),following:operation(step.following)};
      if(step.remaining)remaining=codes(step.remaining);
      stack.push(item);record({type:'start',...item});
    },
    complete(action,value){
      const id=code(action);
      if(stack.at(-1)?.action===id)stack.pop();
      if(!id)return;
      completed=codes([...completed,id]);remaining=remaining.filter(x=>x!==id);
      if(/^[a-z-]{2,48}$/.test(value??''))observations[id]=value;
      record({type:'complete',action:id});
    },
    snapshot(ledger={}){
      const item=stack.at(-1);
      const {following,...current}=item??{};
      return {completed:[...completed],remaining:[...remaining],current:item?current:undefined,commands,
        nextOperation:item?current:undefined,followingStep:following,
        observations:{...observations},writes:Object.entries(ledger).filter(([k,v])=>code(k)&&['unknown','pending','rejected','confirmed'].includes(v)).map(([action,status])=>({action,status})),
        recent:events.slice(-12)};
    }
  };
}
