import { createRecovery, deviceProbe } from '../ios-stall-recovery.mjs';
import { recoveryDevice } from './device.mjs';
import { sdkRecoveryDevice } from './sdk-recovery.mjs';
import { createTakeover } from './takeover.mjs';

// The launcher and live acceptance use the same session bindings and handoff policy.
export function runnerRecovery({id,caseRepo,config,lease,timing,request,device,info,offline=false}) {
  const mode=config.mode??'sdk';
  const settings={...config,mode,...(offline?{key:undefined}:{})};
  const takeover=mode==='off'?undefined:createTakeover({
    id,caseRepo,lease,info,uncertain:device.uncertain,config:settings,remaining:timing.remaining,pause:timing.pause,
    observe:recoveryDevice(device),sdkDevice:sdkRecoveryDevice(device),
    canUseModel:()=>!offline && !device.uncertain(),
  });
  // This layer handles local rules only. All network access goes through the takeover budget.
  return createRecovery({id,caseRepo,key:settings.key,model:settings.model,probe:deviceProbe({request,context:device.context}),
    takeover,now:timing.now,remaining:timing.remaining,localFirst:true,canUseModel:()=>false});
}
