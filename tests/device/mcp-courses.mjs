// Explicit live check. Run manually with the installed test app and one USB device.
import { controller } from '../../ios-mcp-server.mjs';
import { setTimeout as delay } from 'node:timers/promises';
import assert from 'node:assert/strict';
const { call, release } = controller();
async function switchPage(path) {
  const deadline = Date.now() + 12000;
  do {
    const views = (await call('get_webviews')).webviews.filter(item => item.url.endsWith(path));
    if (views.length === 1) return call('switch_context', { id: views[0].id });
    await delay(300);
  } while (Date.now() < deadline);
  throw Error('未找到唯一的目标 WebView ' + path);
}
async function click(text, native = false) {
  const result = await call('wait_for_element', { text, native, timeoutMs: 15000 });
  const targets = result.elements?.filter(el => el.label === text && el.clickable);
  assert.equal(targets?.length, 1, `需要唯一可点击的${text}`);
  await call('click_element', { id: targets[0].id });
}
try {
  await call('start_test_session');
  await call('launch_app', { restart: true });
  await click('学习', true);
  await switchPage('/learningIndex');
  await click('全部课程');
  await switchPage('/totalSession');
  const text = '全部课程';
  assert.ok((await call('wait_for_element', { text })).matched);
  const { segment: id } = await call('verify_step', { text });
  assert.ok(id, '未保存 MCP 片段');
  console.log('录制完成', id);
  await call('launch_app', { restart: true });
  const result = await call('replay_segment', { id });
  assert.ok(result.verified);
  console.log('独立回放通过', result);
} finally { await release(); }
