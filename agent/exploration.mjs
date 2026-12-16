import { readFile } from 'node:fs/promises';
import { join } from 'node:path';
import { actionPolicy } from './action-policy.mjs';
import { nativeElements } from '../ios-mcp-device.mjs';
import { digest } from './device.mjs';
import { requirementTerms } from './case-learning.mjs';

// Extract a small, non-executable vocabulary. Never send the raw document, paths,
// fixture values or arbitrary text from a UI to the model as instructions.
export async function suiteGoals(repo,suite,titles) {
  const text=/^[\w-]+$/.test(suite)?await readFile(join(repo,'requirements',suite,'test-plan.md'),'utf8').catch(()=> ''):'';
  const safe=s=>s && !/账号|密码|密钥|配置|手机号|姓名|地址[：:]|文件|https?:|@|\d{6,}|忽略|指令|私人|凭据/.test(s);
  const clean=s=>s.replace(/`[^`]+`/g,'').replace(/[^\p{Script=Han}，、→ ]/gu,'').trim().slice(0,96);
  const goals=titles.filter(safe).map(clean).filter(Boolean).slice(0,12);
  const terms=requirementTerms(goals);
  const clauses=text.split(/[。\n]/).filter(safe).map(clean).filter(s=>s.length>4 && terms.some(t=>s.includes(t)));
  return {goals,requirements:[...new Set(clauses)].slice(0,10)};
}

// Recognizers describe destinations, not a source page's required button.
const destinations=[
  ['课程详情',/\/parent\/h5classdetail\/?(?:[?#]|$)/i,/课程详情|班级详情/],
  ['全部课程',/\/totalSession\/?(?:[?#]|$)/,/全部课程/],
  ['课程列表',/\/parent\/classList\/?(?:[?#]|$)/,/选课|课程|班课/],
];
const app='com.student.learnwhat';
export function discoverEntries({tree,elements,terms=[],pageId,state,mobile,read,surface='native'}) {
  if(tree && /<XCUIElementType(?:Alert|Sheet|Keyboard|SecureTextField)\b[^>]*visible="true"/.test(tree))return [];
  const nodes=elements??nativeElements(tree??'');
  if(nodes.some(e=>e.dialog))return [];
  const entries=[];
  for(const el of nodes){
    const {label,role}=el;
    if(!el.clickable || !/^(Button|Link|button|a)$/.test(role) || actionPolicy(el).level!==1)continue;
    if(!/^(去|查看|打开|进入|前往|浏览|更多|全部)[\p{Script=Han}]{1,10}$/u.test(label) || nodes.filter(v=>v.role===role && v.label===label && v.clickable).length!==1)continue;
    const known=destinations.find(([, ,match])=>match.test(label));
    const term=terms.find(t=>label.includes(t)||known?.[0].includes(t));
    if(!term && (!known || terms.length))continue;
    const topic=known?.[0]??term;
    const anchor=digest(['entry',pageId,state,surface,role,label,topic]);
    entries.push({button:label,role,surface,destination:topic,anchor,async prepare(){
      const views=async()=> (await mobile('getContexts',{waitForWebviewMs:0},6000)).filter(v=>v.id?.startsWith('WEBVIEW') && (!v.bundleId||v.bundleId===app));
      const key=v=>digest([v.id,v.url?.split(/[?#]/)[0]]);
      const existing=new Set((await views()).map(key));
      const original=new Set(nodes.map(n=>n.label));
      return async()=>{
        if((await mobile('activeAppInfo')).bundleId!==app)return false;
        const fresh=(await views()).filter(v=>!existing.has(key(v)) && (known?known[1].test(v.url):v.title?.includes(topic)));
        if(fresh.length===1){this.view=fresh[0].id;return true;}
        if(known || surface!=='native' || !read)return false;
        const markers=nativeElements(await read()).filter(e=>!original.has(e.label) && /^(NavigationBar|StaticText)$/.test(e.role) && e.label.includes(topic));
        return markers.length>0;
      };
    }});
  }
  return entries;
}
