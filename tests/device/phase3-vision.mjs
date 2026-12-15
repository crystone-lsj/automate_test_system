// Offline against WDA evidence. Does not connect to the phone or issue a tap.
import { mkdtemp, readFile, rm } from 'node:fs/promises';
import { tmpdir } from 'node:os';
import { join, resolve } from 'node:path';
import assert from 'node:assert/strict';
import { localVision } from '../../locator/vision.mjs';
import { inspectUnrecognized, optionalResultGuard } from '../../学什么测试用例仓库/pages/optional-result.mjs';
const files = process.argv.slice(2);
assert.ok(files.length, '请传入「未能识别到题目」的失败截图路径');
const work = await mkdtemp(join(tmpdir(), 'gs-local-vision-'));
try {
  for (const file of files) {
    const image = await readFile(file);
    const recognize = localVision({ tools: resolve('.ios-smoke-tools'), work, screenshot: async () => image, note: console.log });
    const lines = await recognize('ocr');
    const close = await recognize('close');
    const back = await recognize('back');
    const normal = inspectUnrecognized(lines,'第5讲','ocr');
    const hidden = inspectUnrecognized(lines.filter(n => n.label !== '关闭'),'第5讲','ocr',close);
    assert.ok(normal?.close && hidden?.close && back.length === 1, '定位结果缺失或不唯一');
    assert.ok(Math.abs(normal.close.x-hidden.close.x)<.03);
    const frame = { type:'XCUIElementTypeApplication', x:0, y:0, width:834, height:1112 };
    let time=0;
    const taps = [];
    const guard = optionalResultGuard({ before:{classId:'a',lessonId:'b',lessonTitle:'第5讲'},topic:{key:'q',title:'第1题'},
      read:async()=>[frame],tap:async box=>taps.push(box),locator:{recognize},clock:()=>time });
    time=5100;
    await assert.rejects(guard(),{code:'HW_TOPIC_UNRECOGNIZED'});
    assert.equal(taps.length,1);
    assert.ok(taps[0].x < frame.width / 2);
    console.log(`${file} · OCR 识别弹窗，移除关闭文案后 OpenCV 唯一匹配关闭按钮及返回箭头，模拟点击落在左侧关闭区域`);
  }
} finally { await rm(work,{recursive:true,force:true}); }
