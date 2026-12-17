import { request } from 'node:http';
import { createInterface } from 'node:readline';

const [socketPath, token, mode] = process.argv.slice(2);
const pilotTools = [
  { name: 'observe', description: '读取当前页面和本用例当前允许的动作。', inputSchema: { type: 'object', properties: {}, additionalProperties: false } },
  { name: 'act', description: '执行 observe 返回的一项允许动作。每次执行后必须重新 observe。', inputSchema: {
    type: 'object', properties: { revision: { type: 'integer' }, action: { type: 'string' } }, required: ['revision', 'action'], additionalProperties: false,
  } },
];

function forward(name, args) {
  return new Promise((resolve, reject) => {
    const call = request({ socketPath, path: '/tool', method: 'POST', headers: { authorization: `Bearer ${token}`, 'content-type': 'application/json' } }, response => {
      let body = '';
      response.setEncoding('utf8');
      response.on('data', chunk => { body += chunk; });
      response.on('error', reject);
      response.on('end', () => {
        try { resolve(JSON.parse(body)); } catch (error) { reject(error); }
      });
    });
    call.on('error', reject);
    call.end(JSON.stringify({ name, args }));
  });
}

const standalone = !socketPath && !token;
const api = standalone ? await import('./ios-mcp-server.mjs') : null;
const client = api?.controller();
const tools = standalone ? api.definitions : ['device','device-source'].includes(mode) ? [...(await import('./agent/sdk-device.mjs')).deviceDefinitions] : ['proposal','business'].includes(mode) ? pilotTools.map(tool => ({...tool,
  description:tool.name === 'act' ? 'Propose one allowed action for the current revision. No device mutation. The runner will verify it independently.' : 'Return the current sanitized checkpoint and offered actions.',
  annotations:{readOnlyHint:true,destructiveHint:false,openWorldHint:false},
})) : pilotTools;
if(mode==='device-source'){
  const {sourceTool}=await import('./analysis/tools.mjs');
  tools.push(sourceTool);
}
if(mode==='business'){
  const {businessTool,designTool}=await import('./analysis/tools.mjs');
  tools.push(businessTool,designTool);
}
const lines = createInterface({ input: process.stdin });
const reply = message => process.stdout.write(`${JSON.stringify({ jsonrpc: '2.0', ...message })}\n`);
for (const signal of ['SIGTERM','SIGINT']) process.once(signal, () => { lines.close(); process.stdin.destroy(); });
for await (const line of lines) {
  let rpc;
  try { rpc = JSON.parse(line); } catch { continue; }
  if (!Object.hasOwn(rpc, 'id')) continue;
  try {
    let result;
    if (rpc.method === 'initialize') {
      result = { protocolVersion: ['2025-11-25', '2025-06-18', '2025-03-26', '2024-11-05'].includes(rpc.params?.protocolVersion)
        ? rpc.params.protocolVersion : '2025-06-18', capabilities: { tools: {} }, serverInfo: { name: 'ios-test', version: '1.0.0' } };
    } else if (rpc.method === 'ping') result = {};
    else if (rpc.method === 'tools/list') result = { tools };
    else if (rpc.method === 'tools/call' && tools.some(tool => tool.name === rpc.params?.name)) {
      const value = standalone
        ? await client.call(rpc.params.name, rpc.params.arguments ?? {})
        : await forward(rpc.params.name, rpc.params.arguments ?? {});
      result = value.content ? value : { content: [{ type: 'text', text: JSON.stringify(value) }], ...(value.error ? { isError: true } : {}) };
    } else {
      reply({ id: rpc.id, error: { code: -32601, message: 'Unsupported method' } });
      continue;
    }
    reply({ id: rpc.id, result });
  } catch (error) {
    if (standalone && rpc.method === 'tools/call') {
      reply({ id: rpc.id, result: { isError:true, content:[{ type:'text', text:api.friendlyError(error) }] } });
      continue;
    }
    reply({ id: rpc.id, error: { code: -32603, message: '无法连接 iOS 测试运行器' } });
  }
}

await client?.release().catch(() => {});
