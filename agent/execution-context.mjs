import { digest } from './device.mjs';

// Titles are for the terminal and reports. Only script-owned IDs and policy
// metadata are returned to the recovery and model layers.
export function executionContext(suiteId,onWrite) {
  let caseId, page={}, previousPage, history=[], writes=new Map();
  function current() {return {...page,previousPage,history:[...history]};}
  return {
    reset(id) { caseId=id; page={}; previousPage=undefined; history=[]; writes=new Map(); },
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
    async once(key,operation) {
      if(writes.has(key))throw Object.assign(Error('本条用例已发起该业务操作，禁止重复执行'),{code:'WRITE_FENCED'});
      writes.set(key,'unknown');
      onWrite?.(key,'unknown');
      const result=await operation();
      writes.set(key,'confirmed');
      onWrite?.(key,'confirmed');
      return result;
    },
    ledger:()=>Object.fromEntries(writes),
  };
}
export function faultIdentity(info,reason,state) {
  const {build,account,stepId,currentPage,expectedState,intent,phase,choices,activeStep,expected}=info;
  return digest([build,account,stepId??activeStep,currentPage,expectedState??expected,intent,phase,choices,reason,state]);
}
export function canResume({intent='observe',phase}) {
  return ['observe','navigate','select'].includes(intent) && !['assertion','handoff','submission','manual'].includes(phase);
}
