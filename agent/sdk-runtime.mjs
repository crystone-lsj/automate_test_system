import { existsSync } from 'node:fs';
import { fileURLToPath } from 'node:url';

// Keep SDK discovery independent of any business test or login flow.
export async function loadCodex() {
  const location = new URL('../.ios-smoke-tools/codex/node_modules/@openai/codex-sdk/dist/index.js', import.meta.url);
  try { return (await import(location)).Codex; }
  catch (cause) { throw Object.assign(Error('请先安装本项目的 Codex SDK。',{cause}),{code:'IOS_CODEX_BLOCKED'}); }
}
export function codexPath() {
  const desktop='/Applications/ChatGPT.app/Contents/Resources/codex-cli/CodexCLI.app/Contents/MacOS/codex';
  const cli=fileURLToPath(new URL('../.ios-smoke-tools/codex/node_modules/.bin/codex',import.meta.url));
  return process.env.IOS_CODEX_BIN || [desktop,cli].find(path=>existsSync(path)) || 'codex';
}
