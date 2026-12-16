import {mkdir,readFile,rename,writeFile,rm} from 'node:fs/promises';
import {randomUUID} from 'node:crypto';
import {join} from 'node:path';
import {digest} from './device.mjs';
import {validSteps} from './case-learning.mjs';

// Index related pages, controls and verified edges together. Persist only hashes
// and a bounded set of declarative, replayable operations. Never store UI text.
export function knowledgeStore(repo,identity,notice=console.warn) {
  const dir=join(repo,'regressions/agent/ios/knowledge');
  function key(signature,screen,goal){
    const {build,account,expectedState,choices=[],intent}=identity();
    if(!build || !account || choices.length || intent==='write')return;
    return digest(['ios-nav-v1',build,account,expectedState,goal,signature,screen]);
  }
  const file=id=>join(dir,`${id}.json`);
  async function read(id){
    if(!id)return;
    try {
      const raw=await readFile(file(id),'utf8');
      if(raw.length>32768)return;
      const data=JSON.parse(raw);
      if(data.version===1 && data.id===id && data.status==='verified' && validSteps(data.steps) &&
        data.checksum===digest([id,data.steps]))return data.steps;
    }catch(e){if(e.code!=='ENOENT')notice('[历史知识] 跳过损坏的导航记录');}
  }
  async function save(id,status,steps=[],reason='') {
    if(!id || !['verified','invalid','failed'].includes(status))return;
    if(status==='verified' && !validSteps(steps))return;
    const path=file(id),tmp=`${path}.${randomUUID()}.tmp`;
    try {
      await mkdir(dir,{recursive:true});
      const previous=await read(id);
      if(status!=='verified')steps=previous??[];
      const data={version:1,id,status,steps,checksum:digest([id,steps]),updated:new Date().toISOString(),
        pages:[...new Set(steps.flatMap(s=>[s.before,s.after]))],controls:steps.filter(s=>s.action==='click_element').map(s=>s.target),
        fault:reason?digest(reason):undefined};
      await writeFile(tmp,JSON.stringify(data),{flag:'wx',mode:0o600});
      await rename(tmp,path);
    } catch {notice('[历史知识] 保存失败，保留原用例结果');}
    finally {await rm(tmp,{force:true}).catch(()=>{});}
  }
  return {key,read,save};
}
