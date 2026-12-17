import { digest } from './device.mjs';

// Titles are for the terminal and reports. Only script-owned IDs and policy
// metadata are returned to the recovery and model layers.
export function executionContext(suiteId,onWrite) {
  let caseId, page={}, previousPage, history=[], writes=new Map();
  const attempts=new Map(),events=[];
  const fenced=()=>Object.assign(Error('业务操作已发起或未确认拒绝，禁止重复执行'),{code:'WRITE_FENCED'});
  function update(key,status){writes.set(key,status);onWrite?.(key,status);}
  function current() {return {...page,previousPage,history:[...history]};}
  return {
    reset(id) { attempts.clear();events.length=0;caseId=id; page={}; previousPage=undefined; history=[]; writes=new Map(); },
    begin(title,{pageId,stepId=pageId,phase='business',intent='observe',expectedState,choices=[]}={}) {
      previousPage=page.pageId;
      if (page.stepId) history=[...history.slice(-5),page.stepId];
      page={suiteId,caseId,title,pageId,stepId,phase,intent,expectedState,choices};
    },
    current,
    info({build,activeStep,origin}={}) {
      const {pageId,stepId,phase,intent,expectedState,choices}=page;
      return {currentPage:pageId,previousPage,stepId,phase,intent,expectedState,choices,build,origin,
        activeStep:activeStep?.action??stepId,expected:activeStep?.expected??expectedState,
        recentSteps:activeStep?.prior??[...history]};
    },
    async once(key,operation,options={}) {
      const object=options.object && digest([key,options.object]);
      const prev=attempts.get(key);
      if(writes.has(key) && !(key==='add-course' && writes.get(key)==='rejected' && object &&
        prev?.object && !events.some(e=>e.object===object)))throw fenced();
      const event={key,object,command:'sent',outcome:'unknown'};
      events.push(event);attempts.set(key,event);update(key,'unknown');
      let result;
      try{result=await operation();}catch(error){event.command='uncertain';throw error;}
      event.command='acknowledged';
      event.outcome=options.verify?'pending':'confirmed';update(key,event.outcome);
      return result;
    },
    resolveWrite(key,status,object){
      const event=attempts.get(key);
      if(!event || event.outcome!=='pending' || (event.object && event.object!==digest([key,object])) ||
        !(status==='confirmed' || status==='rejected' && key==='add-course' && event.object))throw fenced();
      event.outcome=status;update(key,status);
    },
    operations:()=>events.map(({object,...entry},index)=>({...entry,attempt:index+1})),
    ledger:()=>Object.fromEntries(writes),
  };
}
export function faultIdentity(info,reason,state) {
  const {build,account,stepId,currentPage,expectedState,intent,phase,choices,activeStep,expected}=info;
  return digest([build,account,stepId??activeStep,currentPage,expectedState??expected,intent,phase,choices,reason,state]);
}
export function canResume({intent='observe',phase}) {
  return ['observe','navigate','select'].includes(intent) && !['handoff','submission','manual'].includes(phase);
}
