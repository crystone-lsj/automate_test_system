import { execFile } from 'node:child_process';
import { promisify } from 'node:util';
import { dirname, join } from 'node:path';
import { fileURLToPath } from 'node:url';
import { readFile, writeFile, rm, rename, access } from 'node:fs/promises';
import { createHash, randomUUID } from 'node:crypto';
const exec = promisify(execFile);
const root = dirname(fileURLToPath(import.meta.url));
const templates = { back: [0, 0, 0.23, 0.24], close: [0.1, 0.24, 0.56, 0.83] };
export function localVision({ tools, work, screenshot, note = () => {}, remaining = n => n }) {
  const failed = new Set();
  let reader;
  async function compile() {
    const source = join(root, 'recognize.swift');
    const key = createHash('sha256').update(await readFile(source)).digest('hex').slice(0, 12);
    const path = join(tools, `ocr-${key}`);
    try { await access(path); } catch {
      const tmp = `${path}-${randomUUID()}`;
      try {
        await exec('/usr/bin/xcrun', ['swiftc','-module-cache-path',join(tools, 'swift-module-cache'),source,'-o',tmp], {timeout:remaining(30000)});
        await rename(tmp, path);
      } finally { await rm(tmp, {force:true}); }
    }
    return path;
  }
  return async function recognize(method = 'ocr', {assertion=false}={}) {
    if (failed.has(method)) return [];
    const file = join(work, `local-${randomUUID()}.png`);
    try {
      const binary = method === 'ocr' ? await (reader ??= compile()) : join(tools,'vision/bin/python');
      const image = await screenshot();
      await writeFile(file, Buffer.from(image,'base64'), {mode:0o600, flag:'wx'});
      const args = method === 'ocr' ? [file] : [join(root, 'match.py'), file, join(root,`${method}.png`), JSON.stringify(templates[method])];
      const { stdout } = await exec(binary, args, { timeout: remaining(6500) });
      const boxes = JSON.parse(stdout);
      if (method !== 'ocr') return boxes ? [{ ...boxes, method: 'template' }] : [];
      // A dimmed heading is a page anchor only. Require two agreeing readings at lower confidence.
      const title = item => item.label.replace(/\s+/g, '');
      return boxes.filter(item => item.confidence >= 0.75 ||
        (assertion && item.confidence>=.5 && /[¥￥]|应付款|应付金额/.test(item.label)) || (item.confidence >= .5 && /^第\d+讲专属探索$/.test(title(item)) &&
        boxes.some(other => other !== item && other.confidence >= .5 && title(other) === title(item) && Math.abs(other.y - item.y) > .025)))
        .map(item => ({ ...item, method }));
    } catch {
      failed.add(method);
      note(`本轮本地识别不可用（${method}），已跳过该定位方式`);
      return [];
    } finally { await rm(file, {force: true}).catch(() => {}); }
  };
}
