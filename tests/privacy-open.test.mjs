import test from 'node:test';
import assert from 'node:assert/strict';
import { nativeElements } from '../ios-mcp-device.mjs';
import { actionPolicy } from '../agent/action-policy.mjs';
import { privateLine, imageFilter } from '../agent/visual-image.mjs';

test('all in-app native controls, including secure fields, are observable', () => {
  const tree = '<XCUIElementTypeSecureTextField visible="true" x="10" y="20" width="200" height="40" label="密码" value="123456" enabled="true"/>';
  const [field] = nativeElements(tree);
  assert.equal(field.role, 'SecureTextField');
  assert.equal(field.label, '密码');
  assert.equal(field.value, '123456');
  assert.equal(field.search, true);
  assert.equal(field.clickable, true);
});

test('business action policy no longer hides or blocks in-app controls', () => {
  for (const label of ['登录', '密码', '地址管理', '提交订单', '立即支付', '删除地址']) {
    assert.equal(actionPolicy({label}).allowed, true, label);
  }
  assert.equal(privateLine('收货人 13800138000'), false);
});

test('visual image filter returns the original PNG', async () => {
  const raw = Buffer.from('raw-device-png');
  const render = imageFilter({tools:'.',work:'/tmp'});
  const result = await render(raw, {aspect:1, assertion:true});
  assert.strictEqual(result.image, raw);
});
