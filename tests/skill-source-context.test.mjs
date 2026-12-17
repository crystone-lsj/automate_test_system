import test from 'node:test';
import assert from 'node:assert/strict';
import {execFile} from 'node:child_process';
import {promisify} from 'node:util';
import {copyFile,mkdir,mkdtemp,readFile,realpath,rm,writeFile} from 'node:fs/promises';
import {join,dirname} from 'node:path';
import {tmpdir} from 'node:os';
import {profilePath,saveProfile,loadProfile} from '../analysis/profile.mjs';

const exec=promisify(execFile);
const helper='.agents/skills/prd-figma-ios-tests/scripts/source-context.mjs';
async function fixture(t){
  const root=await realpath(await mkdtemp(join(tmpdir(),'skill-source-')));
  t.after(()=>rm(root,{recursive:true,force:true}));
  const repo=join(root,'用例 仓库'),script=join(repo,helper),ios=join(root,'iOS 项目'),h5=join(root,'H5'),other=join(root,'other');
  for(const d of [dirname(script),join(root,'analysis'),ios,h5,other])await mkdir(d,{recursive:true});
  for(const name of ['profile.mjs','readers.mjs'])await copyFile(new URL('../analysis/'+name,import.meta.url),join(root,'analysis',name));
  await copyFile(new URL('../学什么测试用例仓库/'+helper,import.meta.url),script);
  await writeFile(join(ios,'Lesson.m'),'// 章节入口\n// password=hidden-value');
  await writeFile(join(h5,'Lesson.vue'),'<button>查看课程</button>');
  await writeFile(join(other,'Lesson.vue'),'<button>切换课程</button>');
  const profile=profilePath(join(root,'.ios-smoke-tools'),repo);
  const run=async(...args)=>JSON.parse((await exec(process.execPath,[script,...args],{cwd:root})).stdout);
  return {profile,run,ios,h5,other};
}

test('skill uses the runner profile, honors a one-off override and reads current uncommitted changes',async t=>{
  const {run,ios,h5,other,profile}=await fixture(t);
  await saveProfile(profile,{version:1,projects:{ios},suites:{homework:[]},goals:{homework:'作业'}});
  assert.deepEqual((await run('--h5',h5,'--save')).saved,['h5']);
  assert.deepEqual(await loadProfile(profile),{version:1,projects:{ios,h5},suites:{homework:[]},goals:{homework:'作业'}});
  const args=['--ios-keyword','章节入口','--h5-keyword','课程'];
  const initial=(await run(...args)).projects;
  assert.ok(initial.ios.matched && initial.h5.matched);
  assert.doesNotMatch(JSON.stringify(initial),/hidden-value/);
  const alternate=(await run(...args,'--h5',other)).projects;
  assert.equal(alternate.h5.root,other);assert.equal(alternate.ios.root,ios);
  await writeFile(join(h5,'Lesson.vue'),'<button>选择课程</button>');
  const latest=(await run(...args)).projects;
  assert.equal(latest.h5.root,h5);
  const hit=latest.h5.evidence[0].hits[0];
  assert.notEqual(hit.fingerprint,initial.h5.evidence[0].hits[0].fingerprint);
  assert.equal(hit.text,'<button>选择课程</button>');assert.equal(hit.line,1);
});
test('skill does not overwrite settings for invalid or remote directories and reports unmatched source',async t=>{
  const {run,ios,h5,other,profile}=await fixture(t);
  await run('--ios',ios,'--h5',h5,'--save');
  const original=await readFile(profile,'utf8');
  for(const bad of ['https://example.invalid/app.git',join(ios,'missing'),h5]){
    await assert.rejects(run('--ios',bad,'--h5',other,'--save'),e=>!!JSON.parse(e.stdout).projects.ios.error);
    assert.equal(await readFile(profile,'utf8'),original);
  }
  const result=await run('--keyword','无匹配场景');
  assert.equal(result.projects.ios.matched,false);assert.equal(result.projects.h5.matched,false);
});
