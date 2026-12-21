import {createInterface} from 'node:readline';
import {join,resolve} from 'node:path';
import {fileURLToPath} from 'node:url';
import {execFile} from 'node:child_process';
import {promisify} from 'node:util';
import {mkdir,mkdtemp,rm,writeFile} from 'node:fs/promises';
import {localVision} from '../locator/vision.mjs';
import {clean} from './readers.mjs';
import {readRecoveryConfig} from '../ios-stall-recovery.mjs';
import {sdkSession} from '../agent/provider.mjs';
import {bind,source,rankSuites,profilePath,loadProfile,saveProfile} from './profile.mjs';
import {createBusiness} from './workspace.mjs';

const repo=resolve(process.env.IOS_TEST_CASE_REPO||'学什么测试用例仓库');
const tools=resolve('.ios-smoke-tools'),file=profilePath(tools,repo);
const reader=createInterface({input:process.stdin,crlfDelay:Infinity});const lines=reader[Symbol.asyncIterator]();
async function ask(q){process.stdout.write(q+' ');const line=await lines.next();if(line.done)throw Error('输入已结束');return line.value.trim();}
async function main(){
  const root=fileURLToPath(new URL('../',import.meta.url));
  const python=join(root,'.ios-smoke-tools','ft-tw-poc','bin','python');
  const {stdout}=await promisify(execFile)(python,['-m','runner.catalog',repo],{cwd:root});
  const suites=JSON.parse(stdout);
  const available=suites.filter(s=>s.id!=='smoke');
  const p=await loadProfile(file);
  const preview=process.argv[2]==='--manage';
  const mode=await ask('1 自动关联已有回归（默认）  2 首次接入或管理资料  3 自然语言任务  0 退出');
  if(mode==='0')return;
  if(!['','1','2','3'].includes(mode))throw Error('模式编号无效');
  let goal=mode==='3'?await ask('请输入任务目标，可在同一行附上飞书或 Figma 链接'):'';
  if(mode==='3'&&!goal)throw Error('任务目标不能为空');
  const links=goal.match(/https?:\/\/[^\s，。；]+/g)??[];
  goal=goal.replace(/https?:\/\/[^\s，。；]+/g,'').trim();
  if(preview){
    for(const task of p.drafts??[])available.push({...task,cases:[]});
    if(mode==='2'){
      console.log('新需求尚未有运行脚本时，输入 new 建立独立分析任务');
    }
  }
  const choices=rankSuites(available,goal);
  choices.forEach((s,i)=>console.log(`  ${i+1}. ${s.title}${goal && s.score?' · 匹配':''}`));
  const answer=await ask(goal?'确认任务所属套件编号（选定后仍由你选择用例）':'选择套件编号（回车选第一项）');
  let suite=choices[Number(answer||(goal?0:1))-1];
  if(preview&&mode==='2'&&answer==='new'){
    const title=clean(await ask('新需求名称'));if(!title||title==='[隐藏]')throw Error('需要有效的需求名称');
    suite={id:'draft-'+Date.now(),title};(p.drafts??=[]).push(suite);available.push({...suite,cases:[]});
  }
  if(!suite)throw Error('未选择有效套件');
  const id=suite.id;
  const oneTime=[];
  for(const link of links)oneTime.push(await source(link.includes('figma.com/')?'design':'prd',link));
  if(mode==='2'||mode==='3'){
    const persistent=mode==='2';
    if(persistent){goal=await ask('本次新需求名称或目标（可留空）');if(goal)(p.goals??={})[id]=goal;}
    for(;;){
      console.log('1 飞书 PRD 或本地 Markdown/TXT   2 Figma 或本地设计稿   3 iOS 目录   4 H5 目录   5 Git 地址（仅登记）');
      console.log('6 授权接口 HAR/JSON   7 授权应用日志   8 查看关联   9 清除套件关联   10 删除单项关联   回车完成');
      const n=await ask(persistent?'选择要保存的资料类型':'选择本轮临时资料类型');if(!n)break;
      if(n==='8'){console.log(p.projects,p.suites[id]??[],oneTime);continue;}
      if(n==='10'){
        const refs=persistent?(p.suites[id]??[]):oneTime;
        const items=[...(persistent?Object.keys(p.projects):[]),...refs];
        items.forEach((item,i)=>console.log(i+1,typeof item==='string'?item:item.path??item.url));
        const item=items[Number(await ask('输入要解除的编号，仅移除关联'))-1];
        if(typeof item==='string')delete p.projects[item];else if(item)refs.splice(refs.indexOf(item),1);
        continue;
      }
      if(n==='9'){if(persistent && await ask('清除该套件的本机关联和目标？输入 YES 确认')==='YES'){delete p.suites[id];if(p.goals)delete p.goals[id];}continue;}
      const type=['','prd','design','ios','h5','git','network','logs'][Number(n)];if(!type)continue;
      try{
        const item=await source(type,await ask('粘贴链接或拖入本地路径'));
        if(persistent)bind(p,id,item);else oneTime.push(item);
        console.log(item.kind==='git'?'已登记 Git 地址，不克隆、不拉取。':item.kind==='reference'?'只保存引用，未读取远程内容。':'已添加资料。');
      }catch(e){console.log(e.message);}
    }
    if(persistent)await saveProfile(file,p);
  }
  const task={suite:id,goal:goal||p.goals?.[id]||'',oneTime};
  if(preview){
    await mkdir(tools,{recursive:true});
    const work=await mkdtemp(join(tools,'preview-'));
    let workspace;
    try{workspace=await createBusiness({repo,tools,suite:available.find(s=>s.id===id),task,offline:process.env.IOS_TRACE_OFFLINE==='1',
      recognize:data=>localVision({tools,work,screenshot:async()=>data.toString('base64')})('ocr')});}
    finally{await rm(work,{recursive:true,force:true});}
    console.log('资料预览',workspace.catalog());
    for(;;){
      const q=await ask('输入关键词搜索，figma 预览设计，ai 通过模型网关分析，回车结束');if(!q)break;
      if(q==='figma'){
        const refs=workspace.catalog().filter(item=>item.kind==='figma');
        refs.forEach((item,i)=>console.log(i+1,item.node??'',item.name,item.status));
        if(!refs.length){console.log('此套件未关联 Figma');continue;}
        const ref=refs[Number(await ask('节点编号'))-1];if(!ref)continue;
        const mode=['','metadata','screenshot','context','variables'][Number(await ask('1 图层结构  2 导出截图  3 设计上下文  4 变量'))];if(!mode)continue;
        const result=await workspace.design({name:ref.name,mode});
        if(result.error)console.log(result.error);
        else if(result.content){
          await mkdir('reports',{recursive:true});
          const folder=await mkdtemp(resolve('reports/figma-'));
          const image=result.content[0],path=join(folder,ref.name+(image.mimeType==='image/png'?'.png':'.jpg'));
          await writeFile(path,Buffer.from(image.data,'base64'),{flag:'wx',mode:0o600});console.log('Figma 设计稿截图',path);
        }else console.log(result.text);
        continue;
      }
      if(q!=='ai'){console.log(await workspace.query({scope:'all',keyword:q}));continue;}
      if(process.env.IOS_TRACE_OFFLINE==='1'){console.log('离线模式，已关闭联网分析');continue;}
      const question=clean(await ask('输入分析目标，回车沿用本轮目标')||task.goal||suite.title);
      const cfg=await readRecoveryConfig(tools);if(!cfg.key){console.log('未配置网关密钥');continue;}
      const client=await sdkSession({...cfg,business:workspace});
      try{
        const context=workspace.begin({id:'analysis',title:question});
        const result=await client.decide({planning:true,summary:{phase:'analysis',goal:question,context,actions:['analysis-complete','insufficient-evidence']},signal:AbortSignal.timeout(150000)});
        console.log('分析建议',String(result.explanation??'').split('\n').map(clean).join('\n'));
        console.log('本轮引用', (await workspace.report()).queries);
      }finally{await client.close();}
    }return;
  }
  console.log(`已选择 ${suite.title}，仅本地源码查询。启动后将向配置的模型网关提供脱敏资料片段。`);
  await writeFile(process.argv[2],JSON.stringify(task),{mode:0o600});
  console.log('本轮任务已准备。');
}
try{await main();}catch(e){console.error('资料配置失败',e.message);process.exitCode=1;}finally{reader.close();}
