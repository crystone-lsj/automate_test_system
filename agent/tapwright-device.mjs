import { deviceTools } from '../ios-mcp-device.mjs';

const native = 'NATIVE_APP';

// A small, session-owned tool surface modelled on Tapwright's loop.
// It deliberately keeps the raw device session private. The model receives
// only the current observation and calls one action, then gets a fresh view.
export const tapwrightDefinitions = [
  { name: 'look', description: '读取当前屏幕。每次动作后重新读取。', inputSchema: { type: 'object', properties: {}, additionalProperties: false } },
  { name: 'tap', description: '点击最近一次 look 返回的 ref。', inputSchema: { type: 'object', properties: { ref: { type: 'string' } }, required: ['ref'], additionalProperties: false } },
  { name: 'type_text', description: '向最近一次 look 返回的输入框输入文字。密码框也支持。', inputSchema: { type: 'object', properties: { ref: { type: 'string' }, text: { type: 'string' }, replace: { type: 'boolean' }, submit: { type: 'boolean' } }, required: ['ref', 'text'], additionalProperties: false } },
  { name: 'scroll', description: '滚动当前页面。', inputSchema: { type: 'object', properties: { direction: { type: 'string', enum: ['up', 'down'] } }, required: ['direction'], additionalProperties: false } },
  { name: 'back', description: '返回上一页。', inputSchema: { type: 'object', properties: {}, additionalProperties: false } },
  { name: 'open_app', description: '启动或重启被测 App。', inputSchema: { type: 'object', properties: { restart: { type: 'boolean' } }, additionalProperties: false } },
  { name: 'get_webviews', description: '读取当前 H5 WebView 上下文。', inputSchema: { type: 'object', properties: {}, additionalProperties: false } },
  { name: 'switch_context', description: '切换原生或 H5 上下文。', inputSchema: { type: 'object', properties: { id: { type: 'string' } }, required: ['id'], additionalProperties: false } },
  { name: 'wait_for', description: '等待当前页面出现文字。', inputSchema: { type: 'object', properties: { text: { type: 'string' }, timeoutMs: { type: 'integer', minimum: 100, maximum: 30000 } }, required: ['text'], additionalProperties: false } },
  { name: 'verify', description: '验证当前页面是否出现目标文字。', inputSchema: { type: 'object', properties: { text: { type: 'string' } }, required: ['text'], additionalProperties: false } },
  { name: 'screenshot', description: '读取当前屏幕截图。', inputSchema: { type: 'object', properties: {}, additionalProperties: false } },
];

const refOf = element => element.id;
const viewOf = result => ({
  surface: result.surface,
  title: result.title,
  page: result.page,
  loading: !!result.loading,
  blocked: !!result.blocked,
  elements: (result.elements ?? []).map(element => ({
    ref: refOf(element), role: element.role, label: element.label,
    ...(element.context ? { context: element.context } : {}),
    ...(element.identifier ? { identifier: element.identifier } : {}),
    ...(element.dialog ? { dialog: true } : {}),
    clickable: !!element.clickable,
    ...(element.search ? { input: true } : {}),
  })),
});

export function tapwrightDevice({ session, folder, initialContext = native, onTimeout = () => {}, remaining, caseRepo }, factory = deviceTools) {
  const api = factory({ session, folder, caseRepo, initialContext, agentOnly: true, agentOwned: true,
    allowBusinessWrites: true, allowPaymentEntry: true, onTimeout, remaining });
  let context = initialContext;
  let current;
  let revision = 0;
  let closed = false;
  const events = [];

  async function look() {
    const result = await api.invoke(context === native ? 'get_native_elements' : 'get_web_elements', {});
    current = viewOf(result);
    current.revision = ++revision;
    current.context = context;
    events.push({ tool: 'look', revision: current.revision, surface: context === native ? 'native' : 'web' });
    return current;
  }

  function requireRef(ref) {
    if (closed) throw Error('设备会话已结束');
    if (!current || !ref || !current.elements.some(element => element.ref === ref)) throw Error('目标已过期，请先 look');
  }

  async function call(name, args = {}) {
    if (closed) return { error: '设备会话已结束' };
    try {
      let result;
      if (name === 'look') result = await look();
      else if (name === 'screenshot') result = await api.invoke('get_screenshot', {});
      else if (name === 'open_app') result = await api.invoke('launch_app', { restart: !!args.restart });
      else if (name === 'get_webviews') result = await api.invoke('get_webviews', {});
      else if (name === 'switch_context') {
        result = await api.invoke('switch_context', { id: args.id });
        context = result.context;
        current = undefined;
      } else if (name === 'tap') {
        requireRef(args.ref);
        result = await api.invoke('click_element', { id: args.ref });
        current = undefined;
      } else if (name === 'type_text') {
        requireRef(args.ref);
        result = await api.invoke('input_text', { id: args.ref, text: args.text, replace: args.replace !== false, submit: !!args.submit });
        current = undefined;
      } else if (name === 'scroll') {
        result = await api.invoke('scroll_page', { direction: args.direction });
        current = undefined;
      } else if (name === 'back') {
        result = await api.invoke('go_back', {});
        current = undefined;
      } else if (name === 'wait_for' || name === 'verify') {
        result = await api.invoke(name === 'wait_for' ? 'wait_for_element' : 'verify_step', {
          text: args.text, native: context === native, timeoutMs: args.timeoutMs,
        });
      } else return { error: `未知工具 ${name}` };
      events.push({ tool: name, ok: true });
      return result;
    } catch (error) {
      events.push({ tool: name, ok: false, error: String(error.message).slice(0, 180) });
      return { error: String(error.message).slice(0, 300) };
    }
  }

  return {
    call,
    events,
    async close() { closed = true; current = undefined; },
    async look() { return look(); },
    progress() { return { revision, events: events.length, closed }; },
  };
}
