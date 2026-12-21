import {figmaReader,descriptions,designResult} from './figma.mjs';
import {join,extname} from 'node:path';
import {hash,loadProfile,profilePath,suiteKey,bind,source} from './profile.mjs';
import {clean,indexProject,extractRules,fetchPRD,local} from './readers.mjs';
import {evidenceReader} from './evidence.mjs';

export async function createBusiness({repo,tools,suite,task={},offline=false,recognize,fetchDocument=fetchPRD,fetchDrawing,figma=figmaReader()}){
  const id=suiteKey(suite.id),dir=join(repo,'requirements',id);
  const profile=await loadProfile(profilePath(tools,repo));
  if(task.suite && task.suite!==id)throw Error('任务所属套件不匹配');
  for(const item of task.oneTime??[])bind(profile,id,item);
  const docs=[],catalog=[],rules=[],indexes={},queries=[],events=[],inputs=[],readEvidence=evidenceReader();
  let caseId,stepId,start,caseGoal,explanation;
  const goals=JSON.parse(await local(join(dir,'goals.json')).catch(e=>{if(e.code==='ENOENT')return '{}';throw e;}));
  const taskGoal=clean(task.goal||profile.goals?.[id]||'');
  function add(kind,name,text,revision){
    if(!text?.trim())return;
    const lines=text.split('\n').map(clean);
    const entry={kind,name,revision:revision??hash(text),lines:lines.length};
    docs.push({...entry,lines});catalog.push(entry);
    if(['requirement','prd','feishu'].includes(kind))rules.push(...extractRules(text,name));
  }
  const plan=await local(join(dir,'test-plan.md')).catch(()=>null);
  if(plan)add('requirement','test-plan.md',plan.toString());
  const branches=await local(join(repo,'rules',id+'.yaml')).catch(e=>{if(e.code!=='ENOENT')throw e;});
  if(branches)add('requirement','rules/'+id+'.yaml',branches.toString());
  const manifest=JSON.parse(await local(join(dir,'sources.json')).catch(e=>{if(e.code==='ENOENT')return '[]';throw e;}));
  // Shared manifests cannot authorize arbitrary paths, hosts or log collection.
  const remoteItems=[];
  for(const ref of manifest){
    try{
      if(!/^https:\/\//.test(ref.url))throw Error();
      const item=await source(ref.type,ref.url);
      if(['figma','feishu'].includes(item.kind))remoteItems.push({...item,expected:ref.revision});
    }catch{catalog.push({kind:'reference',status:'无效的共享引用'});}
  }
  const designs=new Map(),seen=new Set();
  try{
    for(const item of [...remoteItems,...profile.suites[id]??[]]){
      const {path,url,kind}=item;
      if(seen.has(path??url))continue;seen.add(path??url);
      const name=`${kind}-${hash(path??url).slice(0,8)}`;
      try{
        if(['git','reference'].includes(kind)){catalog.push({kind,name,status:'仅登记，未读取'});continue;}
        if(['network','logs'].includes(kind)){inputs.push({kind,name,path});catalog.push({kind,name,status:'授权本地导入'});continue;}
        if(['feishu','figma'].includes(kind)){
          if(offline){catalog.push({kind,name,status:'离线，未获取'});continue;}
          const result=kind==='feishu'?await fetchDocument(url):fetchDrawing?await fetchDrawing(url):await figma.read(url);
          add(kind,name,result.text,result.revision);
          if(kind==='figma' && result.via){
            const entry=catalog.at(-1);
            entry.status=`Figma ${result.via} · 已读取`;
            entry.node=new URL(url).searchParams.get('node-id')??'file';
            if(result.via==='MCP')designs.set(name,url);
          }
          if(item.expected&&String(item.expected)!==String(result.revision))catalog.at(-1).status=`版本变化 ${item.expected} → ${result.revision}`;
        }else if(['prd','design'].includes(kind)){
          const data=await local(path,12*1024*1024);
          const image=/\.(png|jpg|jpeg)$/i.test(extname(path));
          const text=image?(await recognize?.(data))?.map(e=>e.label).join('\n'):data.toString();
          if(!text)throw Error();add(kind,name,text,hash(data));
        }
      }catch(error){catalog.push({kind,name,status:kind==='figma'?descriptions[error.code]??descriptions.unavailable:'未读取，请检查授权、文件或 CLI'});}
    }
  }finally{await figma.close();}
  for(const [kind,path] of Object.entries({...profile.projects,cases:repo})){
    if(!['ios','h5','cases'].includes(kind))continue;
    try{const index=await indexProject(path,kind);indexes[kind]=index;catalog.push({kind,count:index.count,revision:index.revision,status:'本地工作区，未核对构建版本'});}
    catch{catalog.push({kind,status:'本地目录不可读'});}
  }
  async function refresh(){
    events.length=0;
    for(const input of inputs){
      try{
        const data=await local(input.path,24*1024*1024);
        for(const event of readEvidence(data.toString(),input.kind)){
          const correlated=Boolean(caseId && event.caseId===caseId && event.at && Date.parse(event.at)>=start && Date.parse(event.at)<=Date.now());
          events.push({...event,source:input.name,correlated});
        }
      }catch{events.push({source:input.name,kind:input.kind,status:'证据文件不可读',correlated:false});}
    }
  }
  function correlations(){
    const proven=events.filter(e=>e.correlated);
    const orders=proven.filter(e=>/^PlaceOrder$/i.test(e.operation)).flatMap(e=>e.orders);
    const lists=proven.filter(e=>/OrderList$/i.test(e.operation));
    const overlaps=lists.some(e=>e.orders.some(o=>orders.includes(o)));
    return {currentEvents:proven.length,orderInList:overlaps?'matched':orders.length&&lists.length?'not-seen-in-captured-pages':'unknown'};
  }
  const installed=suite.cases.map(c=>({id:c.id,title:clean(c.title)}));
  let recall=()=>[];
  const scopes=['memory','all','requirements','rules','cases','ios','h5','network','logs','design'];
  const workspace={goal:taskGoal,
    // Local-only, never exposed through query_business. A list response alone
    // cannot identify a newly created order. Ignore failures and ambiguous IDs.
    orderKey:readEvidence.orderKey,
    async createdOrder(since){
      if(!Number.isFinite(since) || since<start)return;
      await refresh();
      const current=events.filter(e=>e.correlated && Date.parse(e.at)>=since &&
        e.fields.success!==false && (e.http===undefined || e.http>=200 && e.http<300));
      const placed=current.filter(e=>/^PlaceOrder$/i.test(e.operation) && e.orders.length);
      const ids=new Set(placed.flatMap(e=>e.orders));
      if(ids.size!==1)return;
      const [key]=ids;
      const listed=current.some(e=>/OrderList$/i.test(e.operation) && e.orders.includes(key) &&
        placed.some(p=>Date.parse(p.at)<=Date.parse(e.at)));
      return {key,listed};
    },
    memoryRules:goals.memoryRules??[],
    revision:hash(JSON.stringify([goals,taskGoal,docs.map(d=>[d.name,d.revision,hash(d.lines.join('\n'))])])),
    bindMemory(store){recall=store.recall;},
    catalog:()=>catalog,
    begin(test){
      caseId=test.id;stepId=undefined;explanation=undefined;start=Date.now();queries.length=0;
      const key=test.source?.id??caseId;
      caseGoal={goal:clean(goals.cases?.[key]??test.title),constraints:(goals.constraints??[]).map(clean),acceptance:(goals.acceptance??[]).map(clean)};
      return {...caseGoal,sources:catalog,candidateRules:rules.slice(0,8),availableCases:installed.slice(0,25)};
    },
    step(name){stepId=name;},
    async design({name,mode='metadata',offset=0}={}){
      if(offline||!designs.has(name)||!['metadata','screenshot','context','variables'].includes(mode)||!Number.isSafeInteger(offset)||offset<0)
        return {error:'设计节点未关联、离线或请求不允许'};
      const ref={stepId,scope:'figma-'+mode,count:0,refs:[name]};queries.push(ref);
      try{
        const result=designResult(await figma.read(designs.get(name),mode),offset);
        ref.count=1;return result;
      }catch(error){return {error:descriptions[error.code]??descriptions.unavailable};}
      finally{await figma.close();}
    },
    explain(text){explanation=text;},
    async query({scope='all',keyword='',path,line=1}={},origin='local'){
      if(!scopes.includes(scope)||typeof keyword!=='string'||keyword.length>100||typeof path!=='string'&&path!==undefined||!Number.isInteger(line)||line<1)throw Error('查询参数无效');
      const term=keyword.trim().toLowerCase();
      if(!term && !path && !['memory','rules','network','logs','cases'].includes(scope))throw Error('需要查询关键词或已知相对文件名');
      let rows=[];
      if(!path && ['memory','all'].includes(scope))rows.push(...recall(term));
      if(scope==='all'||scope==='cases')rows.push(...installed.filter(c=>!path&&JSON.stringify(c).toLowerCase().includes(term)));
      if(scope==='rules')rows.push(...rules.filter(r=>r.text.toLowerCase().includes(term)));
      if(['all','requirements','design'].includes(scope))for(const doc of docs){
        if(scope!=='all' && (scope==='design')!==['design','figma'].includes(doc.kind))continue;
        if(path&&path!==doc.name)continue;
        const lines=doc.lines;const hits=[];
        for(let i=line-1;i<lines.length&&hits.length<12;i++)if(lines[i]&&lines[i]!=='[隐藏]'&&lines[i].toLowerCase().includes(term))hits.push({path:doc.name,line:i+1,text:lines[i].slice(0,360),revision:doc.revision});
        rows.push(...hits);
      }
      if(['network','logs','all'].includes(scope)){
        await refresh();rows.push(...events.filter(e=>(scope==='all'||e.kind===scope)&&JSON.stringify(e).toLowerCase().includes(term)).slice(-12));
      }
      for(const kind of ['ios','h5','cases'])if((scope==='all'||scope===kind)&&indexes[kind]&&(path||term.length>=2))rows.push(...await indexes[kind].search(keyword.trim(),path,line));
      rows=rows.slice(0,48);
      const refs=rows.map(r=>r.path?`${r.path}:${r.line}`:r.operation??r.id??r.source).filter(Boolean);
      queries.push({stepId,scope,origin,count:rows.length,refs:[...new Set(refs)].slice(0,12)});
      return {scope,results:rows,...(['network','logs','all'].includes(scope)?{correlations:correlations()}:{})};
    },
    async report(){await refresh();return {caseId,stepId,explanation,correlations:correlations(),sources:catalog,goal:caseGoal,queries:[...queries],evidence:events.slice(-40),candidateCount:rules.length};},
  };
  return workspace;
}
