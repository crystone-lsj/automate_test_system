import {digest} from './device.mjs';
import {clean} from '../analysis/readers.mjs';
import {privateLine} from './visual-image.mjs';

const restoreError=()=>Object.assign(Error('探索后无法核对原页面，已停止后续脚本'),{code:'RESTORE_FAILED'});
const safeText=s=>clean(s).slice(0,160);
const identity=frame=>frame?.summary?.state??frame?.summary?.page;
const candidates=frame=>(frame?.summary?.controls??[]).filter(c=>c.allowed==='navigate' && !c.selected &&
  c.label && !privateLine(c.label) && frame.actions.includes(`tap:${c.id}`));

// One graph per suite. Edge keys use semantic controls, never temporary MCP IDs.
export function coveragePlanner({decide,log,attempt,variants=[],maxDepth=Infinity,maxMoves=48}){
  const explored=new Set(),scenarios=new Map(),observations=new Map();
  let report,requirements,task,previous;
  function begin(current){
    task=current;previous=undefined;
    requirements=[...new Set([current.business?.goal,...(current.business?.acceptance??[]),
      ...(current.business?.constraints??[]),...current.requirements,current.goal].filter(Boolean).map(safeText))].slice(0,24);
    report={requirements,edges:[],gaps:[],scenarios:[],restored:0};
  }
  function missing(){
    return variants.flatMap(({action,values,text})=>values.filter(v=>!(observations.get(action)??[]).includes(v))
      .map(value=>({action,value,requirement:safeText(text)})));
  }
  function plan(){return {unobserved:missing(),observations:Object.fromEntries(observations),
    scenarios:[...scenarios.values()].slice(-8),gaps:report?.gaps.slice(-8)};}
  function observe(action,value){
    const observation=value??(variants.some(v=>v.action===action && v.values.includes('completed'))?'completed':undefined);
    if(observation && /^[a-z-]{2,48}$/.test(observation))observations.set(action,[...new Set([...(observations.get(action)??[]),observation])]);
  }
  function link(from,to,action,result){
    report.edges.push({from,to,action,result});
    if(report.edges.length>160)report.edges.shift();
  }
  async function explore(initial,{inspect,inspectStable,operate,step,state,ledger={},ready=[],expected,options:toolOptions,onSelect}){
    if(!task || !identity(initial) || !operate || !inspect)return initial;
    const root=identity(initial);
    if(previous && previous.page!==root)link(previous.page,root,previous.step,'script-transition');
    previous={page:root,step};
    const data={...task.evidence,...(/^[a-z-]{2,48}$/.test(state??'')?{state}:{})};
    const stack=[],seen=new Set([root]);
    let frame=initial,moves=0,uncertain=false;
    function options(){
      const controls=candidates(frame);
      return controls.map(c=>{
        const name=safeText(c.label);
        const key=digest([identity(frame),c.role,name,c.source,controls.filter(x=>x.label===c.label).length>1?c.rect:null,requirements,data]);
        return {key,name,action:`visit:${c.id}`,tap:`tap:${c.id}`};
      }).filter(e=>!explored.has(e.key));
    }
    async function move(action,{expected,requireBack=false}={}){
      const source=frame;
      uncertain=true;
      const ok=await operate(action,source.signature);
      moves++;
      frame=ok && inspectStable?await inspectStable({previous:source,expected,requireBack,visual:true}):await inspect();
      if(!identity(frame)) {
        report.edges.push({from:identity(source),to:identity(source),action,result:'settle-timeout'});
        throw restoreError();
      }
      attempt?.(source.summary,action,ok?'performed':'stale',identity(frame));
      uncertain=false;
      return ok;
    }
    async function unwind(){
      const parent=stack.at(-1);
      if(identity(frame)!==parent.to || !frame.actions.includes('back') || !await move('back',{expected:parent.from}) || identity(frame)!==parent.from){uncertain=true;throw restoreError();}
      link(parent.to,parent.from,'back','restored');stack.pop();report.restored++;
      log('[自主探索] 已核对返回页面');
    }
    try{
      while(true){
        const entries=options(),page=identity(frame);
        const gaps=entries.map(e=>({id:e.key,page,entry:e.name}));
        for(const gap of gaps)if(!report.gaps.some(g=>g.id===gap.id))report.gaps.push(gap);
        const available=stack.length<maxDepth && moves+stack.length+2<=maxMoves?entries:[];
        if(!stack.length && !available.length)break;
        if(stack.length && !frame.actions.includes('back')){uncertain=true;throw restoreError();}
        const actions=available.map(e=>e.action);
        if(stack.length)actions.push('return',...requirements.map((_,i)=>`propose:${i}`));
        else actions.push(...ready,'continue-script');
        const selected=await decide('coverage',actions,{task:{id:task.id,goal:task.goal,next:step,expected,options:toolOptions,data,writes:ledger},
          coverage:{...plan(),requirements,entries:available.map(({name,action})=>({name,action})),
            path:stack.map(e=>e.name),remainingMoves:maxMoves-moves},screen:frame.summary},frame.image);
        if(!stack.length && ready.includes(selected)){onSelect(selected);break;}
        if(selected==='continue-script')break;
        if(selected==='return'){await unwind();continue;}
        if(selected.startsWith('propose:')){
          const requirement=requirements[Number(selected.slice(8))],path=stack.map(e=>e.name);
          const id=digest([root,path,page,requirement,data]);
          const scenario={id,source:task.id,requirement,acceptance:task.business?.acceptance??[],precondition:{page:root,data},path,destination:page,status:'CANDIDATE'};
          if(!scenarios.has(id)){
            scenarios.set(id,scenario);report.scenarios.push(scenario);
            log(`[覆盖规划] 新候选场景 · ${path.join(' → ')} · 待业务验证`);
          }
          await unwind();continue;
        }
        const entry=available.find(e=>e.action===selected);
        if(!entry)throw Error('未授权的探索动作');
        explored.add(entry.key);
        log(`[自主探索] ${step} · ${entry.name}`);
        const ok=await move(entry.tap,{requireBack:true}),to=identity(frame);
        link(page,to,entry.name,!ok?'stale':page===to?'unchanged':'visited');
        if(!ok && page!==to){uncertain=true;throw restoreError();}
        if(!ok || page===to)continue;
        report.gaps=report.gaps.filter(g=>g.id!==entry.key);
        stack.push({from:page,to,name:entry.name});
        if(seen.has(to))await unwind();else seen.add(to);
      }
    }finally{
      if(uncertain)throw restoreError();
      while(stack.length)await unwind();
    }
    return frame;
  }
  function transition({before,after,action,changed}){
    if(!report)return;
    link(before,after,action,changed?'fault-navigation':'unchanged');
  }
  return {begin,observe,plan,explore,transition,report:()=>report && structuredClone({...report,unobserved:missing()})};
}
