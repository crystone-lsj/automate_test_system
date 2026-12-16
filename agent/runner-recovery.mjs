import { caseLearning } from './case-learning.mjs';
import { recoveryDevice } from './device.mjs';
import { sdkRecoveryDevice } from './sdk-recovery.mjs';
import { createTakeover } from './takeover.mjs';

// One fault handler per case. Paths and failed attempts can be shared within a suite.
export function runnerRecovery({id,caseRepo,config,lease,timing,device,info,offline=false,suite='ios',failedFaults,connect,entries=[],titles=[],branch}) {
  const mode=config.mode??'sdk';
  const settings={...config,mode,...(offline?{key:undefined}:{})};
  const learning=caseLearning({repo:caseRepo,suite,source:branch?.source??id,entries,titles});
  const observe=recoveryDevice(device);
  const takeover=mode==='off'?undefined:createTakeover({
    id,caseRepo,lease,info,suite,learning,failedFaults,connect,uncertain:device.uncertain,config:settings,
    remaining:timing.remaining,pause:timing.pause,observe,sdkDevice:sdkRecoveryDevice(device),
    canUseModel:()=>!offline && !device.uncertain(),
  });
  return {
    async sample() {
      if(!takeover || branch || device.uncertain() || lease.busy())return;
      const end=Date.now()+7500;
      try {
        const state=await timing.pause(()=>lease.borrow(()=>observe('navigation',{budget:()=>end-Date.now()})));
        if (['protected','unconfirmed','loading'].includes(state.summary.kind) || state.signals.player || !state.summary.controls)return;
        return state.signature;
      } catch {return;}
    },
    branch,applyLearned:takeover?.applyLearned,hasPatch:anchor=>learning.patches(anchor).length>0,
    exception:takeover?.exception,fault:takeover?.fault,handled:takeover?.handled,
    async finish() {
      const agent=await takeover?.finish();
      return {calls:agent?.calls??0,tokens:agent?.tokens??0,events:[],model:settings.model,configured:!!settings.key,agent};
    },
  };
}
