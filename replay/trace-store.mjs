import { randomUUID } from 'node:crypto';
import { mkdir, readFile, rename, rm, writeFile } from 'node:fs/promises';
import { join, dirname } from 'node:path';

export function traceStore(repo, platform, id) {
  if (!['ios', 'android', 'harmony'].includes(platform) || !/^[a-z0-9_-]{1,80}$/i.test(id)) throw Error('轨迹标识无效');
  function path(kind) {
    if (!['candidates', 'verified', 'fragments', 'disabled', 'agent'].includes(kind)) throw Error('未知轨迹目录');
    return join('regressions', kind, platform, `${id}.json`);
  }
  async function read(kind) {
    try {
      const text = await readFile(join(repo, path(kind)), 'utf8');
      if (text.length > 128 * 1024) throw Error('轨迹过大');
      return JSON.parse(text);
    } catch (error) {
      if (error.code !== 'ENOENT') throw error;
    }
  }
  async function write(kind, data) {
    const file = join(repo, path(kind));
    const tmp = `${file}.${randomUUID()}.tmp`;
    await mkdir(dirname(file), { recursive: true });
    try {
      await writeFile(tmp, JSON.stringify(data, null, 2) + '\n', { flag: 'wx', mode: 0o600 });
      await rename(tmp, file);
    } finally { await rm(tmp, { force: true }); }
    return path(kind);
  }
  return { read, write, path, remove: kind => rm(join(repo, path(kind)), { force: true }) };
}
