import test from 'node:test';
import assert from 'node:assert/strict';
import { resolve } from 'node:path';
import { existsSync } from 'node:fs';
import { createRequire } from 'node:module';
import { appiumRuntime } from '../ios-device-session.mjs';

const tools = resolve('.ios-smoke-tools');
const installed = existsSync(resolve(tools, 'node_modules/appium/package.json'));

test('Appium selects a compatible Node without changing the caller environment', {skip: !installed}, async () => {
  const before = process.env.PATH;
  const {version,entry,binary} = await appiumRuntime(tools);
  const load = createRequire(entry);
  const {engines} = load('../appium/package.json');
  assert.ok(load('semver').satisfies(version,engines.node));
  assert.equal(process.env.PATH,before);
  assert.ok(existsSync(binary));
});

test('explicit missing Node override fails before opening the Appium port', {skip: !installed}, async () => {
  await assert.rejects(appiumRuntime(tools,{...process.env,IOS_SMOKE_NODE:'/nonexistent/node'}),/IOS_SMOKE_NODE/);
});

test('incomplete Appium install has a clear diagnostic', async () => {
  await assert.rejects(appiumRuntime(resolve('tests/absent-appium')),/安装学什么测试环境/);
});
