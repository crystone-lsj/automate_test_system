import {mkdirSync,readFileSync,writeFileSync,renameSync} from 'node:fs';
import {randomUUID} from 'node:crypto';
import {join} from 'node:path';
import {digest} from './device.mjs';

const label=x=>typeof x==='string' && /^[a-zA-Z0-9_.:-]{1,96}$/.test(x) && !/\d{7}/.test(x)?x:undefined;
const choice=message=>Object.assign(Error(message),{code:'TASK_CHOICE'});
function load(path){
  try {
    const {data,checksum}=JSON.parse(readFileSync(path,'utf8'));
    if(data?.version!==1 || digest(data)!==checksum)throw Error();
    return data;
  }catch(error){if(error.code!=='ENOENT')throw Error('任务记忆损坏，停止读取，请核对业务写入记录');}
}
function save(path,data){
  const temp=path+'.'+randomUUID();
  writeFileSync(temp,JSON.stringify({data,checksum:digest(data)}),{flag:'wx',mode:0o600,flush:true});
  renameSync(temp,path);
}

// Only host checkpoints and enumerated observations are durable. No SDK text,
// screenshots, live handles, inputs, or executable steps cross a process boundary.
export function taskMemory({tools,suite,account,build,revision,rules=[],log=console.log}){
  if(!suite||!account||!build||!revision)throw Error('任务记忆缺少账号、版本或需求范围');
  const scope=digest([suite,account,build,revision,rules]);
  const dir=join(tools,'task-memory',scope);
  mkdirSync(dir,{recursive:true,mode:0o700});
  const checkpoint=join(dir,'task.json'),knowledge=join(dir,'rules.json');
  const stored=load(knowledge);
  const facts=stored?.facts??[],routes=stored?.routes??[];
  let task,active,previous,resumed=false;
  const persist=()=>save(checkpoint,task);
  function recall(keyword=''){
    const confirmed=facts.flatMap(f=>{
      const rule=rules.find(r=>r.id===f.id && r.values.includes(f.value));
      if(!rule)return [];
      return [{id:rule.id,text:rule.text,action:rule.action,observed:f.value,source:f.source,verifiedAt:f.at}];
    });
    const history=routes.map(r=>({...r,text:`历史导航 ${r.from} → ${r.to}，仅作现场核对参考`,observed:'navigation'}));
    return [...history,...confirmed].filter(r=>JSON.stringify(r).toLowerCase().includes(keyword.toLowerCase())).slice(-32).reverse();
  }
  return {
    recall,
    interrupted:()=>previous?.id,
    start(cases,resume=false){
      const ids=cases.map(c=>c.id);
      if(!ids.every(label))throw Error('任务用例标识无效');
      const old=load(checkpoint);
      if(old?.remaining.length && !resume){
        const current=label(old.active?.id??old.remaining[0])??'待确认';
        const blocked=old.active && (old.active.barrier || Object.keys(old.active.writes).length);
        const hint=blocked?'已进入写入或人工交接，禁止自动重跑，请核对现场后输入 new 归档旧断点':
          '输入 r 恢复，或核对现场后输入 new 归档旧断点再选择新任务';
        throw choice(`存在中断任务：${current}，已结束 ${old.finished.length} 条，剩余 ${old.remaining.length} 条。${hint}`);
      }
      if(resume){
        if(!old?.remaining.length || old.scope!==scope || old.ids.some(id=>!ids.includes(id)))throw choice('未找到匹配的未完成任务，请核对套件、账号、构建、需求及用例');
        if(old.active && (old.active.barrier || Object.keys(old.active.writes).length))throw choice(`${old.active.id} 已进入业务写入或人工交接，禁止重跑，请人工核对现场和订单或作业状态`);
        task=old;previous=old.active;resumed=true;
        log(`[任务恢复] 已结束 ${task.finished.length} 条，剩余 ${task.remaining.length} 条，重新建立前置条件`);
      }else{
        task={version:1,scope,ids,remaining:[...ids],finished:[]};previous=undefined;resumed=false;
      }
      active=undefined;persist();
      return task.remaining.map(id=>cases.find(c=>c.id===id));
    },
    finish(){if(task){task.remaining=[];persist();}},
    archive(){
      if(load(checkpoint)?.remaining.length)renameSync(checkpoint,join(dir,`interrupted-${randomUUID()}.json`));
      task=active=previous=undefined;
    },
    begin(id){
      if(!task?.remaining.includes(id))return;
      active=task.active={id,steps:[],attempts:[],pages:[],writes:{},barrier:false};
      if(previous?.id===id)active.attempts=[...previous.attempts];
      persist();
      if(facts.length||routes.length)log(`[业务记忆] ${id} · 命中 ${facts.length+routes.length} 条已验证经验，重新核对本次现场`);
    },
    page({pageId,stepId,phase,intent}){
      if(!active)return;
      active.page={id:label(pageId),step:label(stepId),phase:label(phase),intent:label(intent)};
      if(['manual','handoff','submission'].includes(phase))active.barrier=true;
      if(active.page.id && active.page.id!==active.pages.at(-1)?.id){
        active.pages.push(active.page);
        active.pages=active.pages.slice(-32);
      }
      persist();
    },
    tool(action,barrier){
      if(!active)return;
      active.tool=label(action);active.barrier||=!!barrier;persist();
    },
    write(key,state){
      if(!active)return;
      active.writes[label(key)??digest(key)]=state;persist();
    },
    attempt(screen,action,outcome,destination){
      if(!active)return;
      const [op,direction]=action.split(':');
      active.attempts.push({step:active.tool,from:digest(screen?.page),surface:label(screen?.surface),op:label(op),
        direction:['left','right','up','down'].includes(direction)?direction:undefined,
        target:digest(action),outcome:label(outcome),to:destination?digest(destination):undefined});
      active.attempts=active.attempts.slice(-32);persist();
    },
    complete(action){
      if(!active)return;
      if(label(action))active.steps.push(action);
      active.tool=undefined;persist();
    },
    context(){return {resumed,finished:task?.finished,remaining:task?.remaining,previous:previous?.id===active?.id?previous:undefined,
      page:active?.page,attempts:active?.attempts.slice(-12),rules:recall().filter(r=>r.action),navigation:recall().filter(r=>r.from),
      guidance:'Use confirmed strategies to plan. Recheck live state. Past observations are not current facts. Never replay writes or skip assertions.'};},
    end(id,status,evidence={}){
      if(!active || active.id!==id)return;
      if(status==='通过'){
        // Retain observed adjacency only, never a replay command or an assertion.
        for(let i=1;i<active.pages.length;i++){
          const from=active.pages[i-1],to=active.pages[i];
          if(![from,to].every(p=>['observe','navigate'].includes(p.intent) && p.phase==='business'))continue;
          const key=digest([from.id,to.id]);
          const index=routes.findIndex(r=>r.id===key);
          if(index>=0)routes.splice(index,1);
          routes.push({id:key,from:from.id,to:to.id,source:id,verifiedAt:new Date().toISOString()});
          if(routes.length>64)routes.shift();
        }
        for(const rule of rules){
          const value=evidence[rule.action]??(active.steps.includes(rule.action)?'completed':undefined);
          if(!rule.values.includes(value)||!active.steps.includes(rule.action)||!active.steps.includes(rule.verify))continue;
          const index=facts.findIndex(f=>f.id===rule.id && f.value===value);
          if(index>=0)facts.splice(index,1);
          facts.push({id:rule.id,value,source:id,at:new Date().toISOString()});
          log(`[业务记忆] ${id} · 已验证 ${rule.id} · ${value}`);
        }
        if(facts.length||routes.length)save(knowledge,{version:1,facts,routes});
      }
      task.finished.push({id,status,steps:active.steps.slice(-12),attempts:active.attempts.slice(-5)});
      task.remaining=task.remaining.filter(item=>item!==id);
      task.active=active=previous=undefined;persist();
    }
  };
}
