import {feedbackExplorer} from './operation-feedback.mjs';
import {aiScheduler} from './ai-scheduler.mjs';
import { knowledgeStore } from './knowledge-store.mjs';
import { deviceTools } from '../ios-mcp-device.mjs';
import { searchTarget } from './target-search.mjs';
import { caseLearning } from './case-learning.mjs';
import { digest, recoveryDevice } from './device.mjs';
import { sdkRecoveryDevice } from './sdk-recovery.mjs';
import { createTakeover } from './takeover.mjs';

// One fault handler per case. Paths and failed attempts can be shared within a suite.
export function runnerRecovery({id,caseRepo,config,lease,timing,device,info,offline=false,suite='ios',failedFaults,scheduler=aiScheduler(),connect,visualFallback,accountScope,log=console.log,entries=[],titles=[],requirements=[],branch,discoverOnSuccess=true,onTransition,diagnose}) {
  const searches=[],queue=[],sampled=new Set();
  const mode=config.mode??'sdk';
  const settings={...config,mode,...(offline?{key:undefined}:{})};
  const feedback=!branch && mode!=='off'?feedbackExplorer({lease,timing,device,info,accountScope,caseRepo,suite,id,log,onTransition}):undefined;
  const learning=caseLearning({repo:caseRepo,suite,source:branch?.source??id,entries,notice:log,titles:[...titles,...requirements]});
  const observe=recoveryDevice(device);
  const takeover=mode==='off'?undefined:createTakeover({
    knowledge:knowledgeStore(caseRepo,()=>({...info?.(),account:accountScope?.()})),
    id,caseRepo,lease,log,info:()=>({...info?.(),requirements,goals:titles.slice(0,8),
      covered:entries.filter(e=>e.suite===suite && e.kind==='branch').map(e=>e.expect.topic).slice(0,12)}),suite,learning,failedFaults,scheduler,connect,visualFallback,diagnose,uncertain:device.uncertain,config:settings,
    remaining:timing.remaining,pause:timing.pause,observe,sdkDevice:sdkRecoveryDevice({...device,log,onTransition}),
    canUseModel:()=>!offline && !device.uncertain(),
  });
  return {
    feedback,terms:learning.terms,discoverOnSuccess,
    async webObservation(site){
      const context=device.context();
      if(!context?.startsWith('WEBVIEW') || device.uncertain() || lease.busy())return;
      const key=digest([site,context]);
      if(sampled.has(key) && !branch)return;
      sampled.add(key);
      try {
        return await timing.pause(()=>lease.borrow(async()=>{
          const end=Date.now()+5500;
          const api=(device.tools??deviceTools)({session:device.session(),folder:device.folder,initialContext:context,
            agentOnly:true,onTimeout:device.timeout,remaining:()=>end-Date.now()});
          const view=await api.invoke('get_web_elements');
          if(!view.blocked && !/\/(order|address|payment|login)(?:\/|$)/i.test(view.page))return {surface:'web',elements:view.elements};
        }));
      }catch{return;}
    },
    choose(matches,observation){
      const pending=matches.filter(m=>!m.existing && (observation.resetAfterRead ||
        !titles.some(t=>t.includes(m.route.button))));
      const selected=observation.resetAfterRead?(pending[0]??matches[0]):undefined;
      for(const m of pending)if(m!==selected && !queue.some(q=>q.anchor===m.route.anchor))
        queue.push({anchor:m.route.anchor,topic:m.route.destination});
      return selected;
    },
    search:takeover && !branch?async({target,check,round})=>{
      const found=await timing.pause(()=>lease.borrow(()=>searchTarget({device,target,check,log,...(round?{ms:6000,maxMoves:3,round}:{})})));
      searches.push(found.trace);
      return found;
    }:undefined,
    // Version-one anchors included the predicate source. Match the already
    // verified target instead, then replay still checks both screen signatures.
    findBranch:route=>entries.find(e=>e.suite===suite && e.kind==='branch' &&
      e.status!=='INVALID' && (!e.origin || e.anchor===route.anchor) && e.expect.type==='destination' && e.expect.topic===route.destination &&
      e.steps.length===1 && e.steps[0].target===digest([route.role??'Button',route.button,undefined,false])),
    async sample() {
      if(!takeover || branch || device.uncertain() || lease.busy())return;
      const end=Date.now()+7500;
      try {
        const state=await timing.pause(()=>lease.borrow(()=>observe('navigation',{budget:()=>end-Date.now()})));
        if (['protected','unconfirmed','loading'].includes(state.summary.kind) || state.signals.player || !state.summary.controls)return;
        if(['intro','dialog'].includes(state.summary.kind))return {obstruction:true};
        return state.signature;
      } catch {return;}
    },
    branch,applyLearned:takeover?.applyLearned,hasPatch:anchor=>learning.patches(anchor).length>0,
    explore:takeover?.explore,exception:takeover?.exception,fault:takeover?.fault,handled:takeover?.handled,
    async finish() {
      const agent=await takeover?.finish();
      if(agent){
        agent.searches=searches;agent.pendingExplorations=queue;
        for(const event of feedback?.records??[]){
          agent.records.push(event);agent.calls+=event.calls;agent.attempts+=event.calls;
          agent.tokens+=event.tokens??0;
          for(const field of ['inputTokens','outputTokens'])agent[field]=(agent[field]??0)+(event[field]??0);
          if(event.tokens===null)agent.unknownUsage++;
          if(event.source==='replay' && event.actions.length)agent.replays++;
          if(event.status==='verified')agent.restored++;
          if(event.script)(agent.learning??=[]).push({kind:'feedback',caseId:id,topic:'安全关闭并返回改选',status:'verified',steps:event.actions.length});
        }
      }
      return {calls:agent?.calls??0,tokens:agent?.tokens??0,events:[],model:settings.model,configured:!!settings.key,agent};
    },
  };
}
