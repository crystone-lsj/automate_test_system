import { execFile } from 'node:child_process';
import { promisify } from 'node:util';
import { homedir } from 'node:os';
import { join } from 'node:path';
import { pathToFileURL } from 'node:url';
import { existsSync } from 'node:fs';
import { deviceAdapter } from './device.mjs';

// Read-only feasibility check. Return device counts, not hardware identifiers.
const exec = promisify(execFile);
export function probeAdapter(platform, run = exec) {
  const adb = join(process.env.ANDROID_HOME || join(homedir(), 'Library/Android/sdk'), 'platform-tools/adb');
  const targets = {
    android: [process.env.ADB || (existsSync(adb) ? adb : 'adb'), ['version'], ['devices']],
    harmony: [process.env.HDC || 'hdc', ['-v'], ['list', 'targets']],
  };
  const [file, version, devices] = targets[platform];
  async function lines(args) {
    const { stdout } = await run(file, args, { timeout: 8000 });
    return stdout.trim().split(/\r?\n/).filter(Boolean);
  }
  return deviceAdapter(platform, {
    version: async () => (await lines(version))[0],
    devices: async () => {
      const rows = await lines(devices);
      return platform === 'android' ? rows.filter(row => /\sdevice$/.test(row)).length
        : rows.filter(row => !/^\[|^Empty|^No /i.test(row)).length;
    },
  });
}
if (process.argv[1] && import.meta.url === pathToFileURL(process.argv[1]).href) {
  for (const platform of ['android', 'harmony']) {
    const adapter = probeAdapter(platform);
    try { console.log(platform, await adapter.execute('version'), '可用设备数', await adapter.execute('devices')); }
    catch (error) { console.error(platform, '设备探测失败', error.code ?? 'timeout'); process.exitCode = 1; }
  }
}
