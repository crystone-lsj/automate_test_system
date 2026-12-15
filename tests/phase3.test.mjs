import test from 'node:test';
import assert from 'node:assert/strict';
import { mkdtemp, rm } from 'node:fs/promises';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import { resolveTarget } from '../locator/hybrid.mjs';
import { createRecovery } from '../ios-stall-recovery.mjs';
import { inspectUnrecognized, optionalResultGuard } from '../学什么测试用例仓库/pages/optional-result.mjs';
import { locateLessonVideo, findPracticeBack } from '../学什么测试用例仓库/pages/after-class-homework.mjs';
import { dismissCaptureWarning } from '../学什么测试用例仓库/pages/system-permissions.mjs';
import { nativePracticeCapture } from '../学什么测试用例仓库/pages/homework-native.mjs';

const button = 'XCUIElementTypeButton';
const label = 'XCUIElementTypeStaticText';
const n = (text,x=10,y=20,type=label) => ({ type, label:text, name:text, x,y,width:100,height:30,enabled:true,visible:true });
const dialog = [n('第 5 讲 专属探索'), n('第 1 题'), n('未能识别到题目',250,300), n('请确认照片包含当前题目的作答',230,340), n('关闭',230,420,button), n('重新拍照',390,420,button)];
const spec = {text:'全部课程', aliases:['所有课程'], scope:'header', identifier:'all', verified:'previous', fuzzy:true};
const target = (label,extra) => ({label,scope:'header',...extra});

test('DOM and native layers prioritize verified data and stay inside current scope', () => {
  const items = [target('全部课程'),target('所有课程'),target('课程',{identifier:'all'}),target('查看全部',{signature:'previous'})];
  for (const method of ['verified','identifier','text','alias']) {
    const hit = resolveTarget(items,spec);
    assert.equal(hit.method,method);
    items.splice(hit.index,1);
  }
  assert.equal(resolveTarget([target('全部课表')],spec).method,'fuzzy');
  for (const bad of [{visible:false},{scope:'other'},{enabled:false},{clickable:false}]) {
    assert.deepEqual(resolveTarget([target('全部课程',bad)],spec),{});
  }
  assert.deepEqual(resolveTarget([target('确认提交',{signature:'previous'})],spec),{});
  assert.deepEqual(resolveTarget([target('第5讲课程')],{text:'第6讲课程',fuzzy:true}),{});
  assert.deepEqual(resolveTarget([target('全部课程'),target('全部课程')],spec),{ambiguous:true});
  assert.deepEqual(resolveTarget([target('全部课程'),target('全部课程',{near:true})],spec),{index:1,method:'anchor'});
});

test('repositioned back arrow and renamed video link are confined to title and first question', () => {
  const app = {...n('',0,0,'XCUIElementTypeApplication'),width:800,height:1000};
  assert.equal(findPracticeBack([app,n('课后练习',300,120), n('',24,121,button), n('返回',680,110,button)]).x,24);
  const xml = (role, text,y) => `<${role} visible="true" enabled="true" label="${text}" x="20" y="${y}" width="70" height="18"/>`;
  const tree = xml(label,'第5讲 专属探索',30)+xml(label,'第 1 题',120)+xml(button,'观看讲解',220)+xml(label,'第2题',400)+xml(button,'播放视频讲解',500);
  assert.equal(locateLessonVideo(tree,'第5讲',resolveTarget).y,220);
  assert.equal(locateLessonVideo(tree,'第6讲',resolveTarget),undefined);
  assert.equal(locateLessonVideo(tree+cells(),'第5讲',resolveTarget),undefined);
  function cells(){return xml(button,'观看讲解',260);}
});

test('capture warning is acknowledged only when visible and uniquely identified',async () => {
  const title = '您当前的网络可能存在安全隐患，请谨慎使用或切换网络环境';
  const tree = `<XCUIElementTypeStaticText visible="true" label="${title}"/>`;
  const calls = [];
  const request = async (_,path) => { calls.push(path);return [{'element-6066-11e4-a52e-4f735466cecf':'approved'}]; };
  assert.equal(await dismissCaptureWarning(tree.replace(title,'确定退出登录吗'),request),false);
  assert.equal(await dismissCaptureWarning(tree.replace('true','false'),request),false);
  await assert.rejects(dismissCaptureWarning(tree,async()=>[{},{}]),/唯一/);
  assert.equal(await dismissCaptureWarning(tree,request),true);
  assert.deepEqual(calls,['/elements','/element/approved/click']);
});

test('practice capture checks the original lesson, active exercise and submission state', () => {
  const data=[n('第5讲 巩固练习'),n('自我巩固 （8题） 必做',20,100,button),n('拍照提交 +33',80,400,button)];
  assert.equal(nativePracticeCapture(data,'第5讲','自我巩固'),data[2]);
  assert.equal(nativePracticeCapture(data,'第2讲','自我巩固'),undefined);
  assert.equal(nativePracticeCapture(data,'第5讲','课堂落实'),undefined);
  data[1].label += ' 已提交';
  assert.equal(nativePracticeCapture(data,'第5讲','自我巩固'),undefined);
});

test('recover a stable safe guide offline and remember only a confirmed action', async t => {
  const repo = await mkdtemp(join(tmpdir(),'phase3-'));
  t.after(()=>rm(repo,{force:true,recursive:true}));
  let now=0, clicked=0, models=0;
  const run = await createRecovery({id:'hw-04',caseRepo:repo,localFirst:true,canUseModel:()=>false,key:'mock',clock:()=>now,
    remaining:()=>20000,decide:async()=>{models++;},probe:async()=>({surface:'native',kind:'guide',guideType:'tutorial',actions:['dismiss-guide'],signature:'one',execute:async()=>{clicked++;return true;}})});
  const guard = run.checkpoint('list');
  now=5100; await guard.stalled({}); now=5900; await guard.stalled({});guard.passed();
  const summary=await run.finish(true);
  assert.equal(clicked,1);assert.equal(models,0);assert.equal(summary.tokens,0);assert.ok(summary.script);
});

test('no local operation can fall through to an AI request during offline replay', async () => {
  let now=0,models=0;
  const run=await createRecovery({id:'hw-03',caseRepo:tmpdir(),key:'mock',clock:()=>now,remaining:()=>30000,canUseModel:()=>false,localFirst:true,
    probe:async()=>({surface:'native',kind:'content',actions:['scroll-list'],signature:'same'}),decide:async()=>{models++;}});
  const guard=run.checkpoint('test'); now=6000;await guard.stalled({});now=7000;await guard.stalled({});
  assert.equal(models,0);assert.equal((await run.finish(false)).calls,0);
});

test('HW-03 and HW-06 preserve evidence first, dismiss once, never retake or mark as graded', async () => {
  const actions=[];
  const check=optionalResultGuard({ before:{classId:'a',lessonId:'b',lessonTitle:'第5讲'},topic:{key:'x',title:'第1题'},
    read:async()=>actions.includes('关闭')?dialog.slice(0,2):dialog, tap:async node=>actions.push(node.label),
    locator:{preserve:async()=>actions.push('evidence')} });
  await assert.rejects(check(),e=>e.code==='HW_TOPIC_UNRECOGNIZED' && /核对原讲次及题号/.test(e.message));
  assert.deepEqual(actions,['evidence','关闭']);
});

test('do not click ambiguous, unrelated, hidden or moved controls', async () => {
  assert.equal(inspectUnrecognized(dialog.slice(0,4),'第5讲'),undefined);
  assert.equal(inspectUnrecognized(dialog,'第3讲').close,undefined);
  assert.equal(inspectUnrecognized([...dialog,dialog[4]],'第5讲').close,undefined);
  assert.equal(inspectUnrecognized([...dialog,n('确认付款')],'第5讲'),undefined);
  let calls=0,taps=0;
  const check=optionalResultGuard({before:{classId:'c',lessonId:'d',lessonTitle:'第5讲'},topic:{key:'x'},
    read:async()=>calls++?[]:dialog, tap:async()=>taps++});
  await assert.rejects(check(),{code:'HW_TOPIC_UNRECOGNIZED'});assert.equal(taps,0);
});

test('real submitOptional control flow detects the failure before WebView lookup and submits once', async () => {
  const { createAfterClassHomework } = await import('../学什么测试用例仓库/pages/after-class-homework.mjs');
  const xml = nodes => nodes.map(item => `<${item.type} visible="true" enabled="true" name="${item.label}" label="${item.label}" x="${item.x}" y="${item.y}" width="${item.width}" height="${item.height}"/>`).join('');
  const camera = [n('拍照',360,920,button),n('示例',10,30,button),n('重拍',150,950,button),{...n('1',120,920),width:18,height:18}];
  const events = [];
  const page = createAfterClassHomework({setStage() {}, beginPage() {}, locator:{preserve:async()=>events.push('preserve')},
    request:async (_,route) => {assert.equal(route,'/source');return xml(events.length ? dialog : camera);},
    mobile: async name => {assert.equal(name,'tap');events.push('submit');},
    nativeRequest:async (route,body) => {
      if (route === '/source') return xml(events.includes('close') ? dialog.slice(0,2) : dialog);
      assert.equal(route,'/wda/tap');assert.equal(body.x,280);events.push('close');
    }});
  await assert.rejects(page.submitOptional({classId:'A',lessonId:'B',lessonTitle:'第5讲'},{title:'第1题',key:'1'}),{code:'HW_TOPIC_UNRECOGNIZED'});
  assert.deepEqual(events,['submit','preserve','close']);
});

test('recorded safe MCP navigation re-locates a renamed label and respects the original page goal', async t => {
  const { deviceTools } = await import('../ios-mcp-device.mjs');
  const { bundleId } = await import('../ios-device-session.mjs');
  const repo=await mkdtemp(join(tmpdir(),'phase3-mcp-'));
  t.after(()=>rm(repo,{force:true,recursive:true}));
  let opened=false, title='学习', clicks=0;
  const { invoke } = deviceTools({ folder:repo, caseRepo:repo, wdaFetch:async url=>{
    let value;
    if (url.endsWith('activeAppInfo')) value={bundleId};
    if (url.endsWith('/source')) value=`<XCUIElementTypeButton visible="true" enabled="true" label="${opened?'全部课程':title}" x="10" y="20" width="110" height="40"/>`;
    if (url.endsWith('/tap')) { clicks++;opened=true; }
    return {ok:true,json:async()=>({value,sessionId:'temporary'})};
  }});
  const [first]=(await invoke('get_native_elements')).elements;
  await invoke('click_element',{id:first.id});
  const {segment}=await invoke('verify_step',{text:'全部课程'});
  title='学习中心';opened=false;
  const result=await invoke('replay_segment',{id:segment});
  assert.equal(result.verified,true); assert.equal(result.localCalls,0); assert.equal(clicks,2);
  assert.equal(result.recoveries[0].method,'alias');
});

test('a hidden close or loss of the dialog body must not become a click', () => {
  const hidden=dialog.map(item=>item.label==='关闭'?{...item,visible:false}:item);
  assert.equal(inspectUnrecognized(hidden,'第5讲').close,undefined);
  assert.equal(inspectUnrecognized(dialog.filter(n=>n!==dialog[3]),'第5讲'),undefined);
  assert.equal(inspectUnrecognized([...dialog,n('相机权限',0,0,'XCUIElementTypeAlert')],'第5讲'),undefined);
});
