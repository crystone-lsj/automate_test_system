import { request } from 'node:http';
import { createInterface } from 'node:readline';

const [socketPath, token, mode] = process.argv.slice(2);
const pilotTools = [
  { name: 'observe', description: '读取当前页面和本用例当前允许的动作。', inputSchema: { type: 'object', properties: {}, additionalProperties: false } },
  { name: 'act', description: '执行 observe 返回的一项允许动作。每次执行后必须重新 observe。', inputSchema: {
    type: 'object', properties: { revision: { type: 'integer' }, action: { type: 'string' } }, required: ['revision', 'action'], additionalProperties: false,
  } },
];

function forward(name, args, endpoint) {
  return new Promise((resolve, reject) => {
    const call = request({ socketPath:endpoint?.socket??socketPath, path: '/tool', method: 'POST', headers: { authorization: `Bearer ${endpoint?.token??token}`, 'content-type': 'application/json' } }, response => {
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
const tapwrightMode = mode === 'tapwright' || mode === 'unified-tapwright';
const tools = standalone ? api.definitions : tapwrightMode ? [...(await import('./agent/tapwright-device.mjs')).tapwrightDefinitions] : ['device','device-source'].includes(mode) ? [...(await import('./agent/sdk-device.mjs')).deviceDefinitions] : ['proposal','business','unified'].includes(mode) ? pilotTools.map(tool => ({...tool,
  description:tool.name === 'act' ? 'Propose one allowed action for the current revision. No device mutation. The runner will verify it independently.' : 'Return the current sanitized checkpoint and offered actions.',
  annotations:{readOnlyHint:true,destructiveHint:false,openWorldHint:false},
})) : pilotTools;
if(mode==='device-source'){
  const {sourceTool}=await import('./analysis/tools.mjs');
  tools.push(sourceTool);
}
const deviceNames=new Set();
let endpoint;
if(mode==='unified' || mode==='unified-tapwright'){
  if (mode === 'unified-tapwright') {
    for (const tool of tools) deviceNames.add(tool.name);
  }
  if (mode === 'unified-tapwright') {
    // The Tapwright-style surface is already the complete device contract.
  } else {
  const {deviceDefinitions}=await import('./agent/sdk-device.mjs');
  const direct=[...deviceDefinitions.map(t=>t.name==='get_screenshot'?{...t,description:'读取本机脱敏的真实截图，无法脱敏时仅提供布局。'}:t),
    {name:'compare_evidence',description:'离线对比本次接管已观察画面中文字出现的次数，不发送设备指令。',
      inputSchema:{type:'object',properties:{text:{type:'string',maxLength:100}},required:['text'],additionalProperties:false}}];
  for(const tool of direct)deviceNames.add(tool.name);
  tools.push(...direct);
  }
}
async function dispatch(name,args){
  if(!deviceNames.has(name))return forward(name,args);
  // One bootstrap exchange. From here on device traffic bypasses the runner.
  endpoint??=await forward('__device_endpoint',{});
  if(endpoint?.legacy)return forward(name,args);
  if(!endpoint?.socket)return {error:'设备不在本回合控制范围'};
  return forward(name,args,endpoint);
}
if(mode==='business'||mode==='unified'||mode==='unified-tapwright'){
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
        : await dispatch(rpc.params.name, rpc.params.arguments ?? {});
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
