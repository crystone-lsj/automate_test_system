import test from 'node:test';
import assert from 'node:assert/strict';
import {terminalProgress} from '../ios-terminal-progress.mjs';

test('case progress carries menu number, code and name, resetting the step sequence each time',()=>{
  const log=[];
  const cases=[{id:'hw-02',title:'HW-02 视频播放'},{id:'home-course-sample',title:'首页入口抽测'}];
  const progress=terminalProgress({log:text=>log.push(text)});
  progress.start(cases[0],cases);progress.step('视频页');progress.step('视频页');progress.step('核对片尾');progress.end('通过');
  progress.start(cases[1],cases);progress.step('选择入口');progress.end('跳过');
  assert.deepEqual(log,[
    '\n[01/02] [HW-02] 视频播放','  [01/02] [HW-02] 步骤 01 · 视频页','  [01/02] [HW-02] 步骤 02 · 核对片尾',
    '[01/02] [HW-02] 通过 · 共 2 个步骤','\n[02/02] [HOME-COURSE-SAMPLE] 首页入口抽测',
    '  [02/02] [HOME-COURSE-SAMPLE] 步骤 01 · 选择入口','[02/02] [HOME-COURSE-SAMPLE] 跳过 · 共 1 个步骤',
  ]);
});
