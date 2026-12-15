// Self contained so the same decision function can run in a WebView.
export function resolveTarget(nodes, spec) {
  const norm = text => String(text ?? '').normalize('NFKC').replace(/\s+/g, '').toLowerCase();
  const oneEdit = (a, b) => {
    if (Math.min(a.length, b.length) < 4 || Math.abs(a.length - b.length) > 1) return false;
    if (a.length > b.length) [a,b] = [b,a];
    let i = 0, j = 0, edits = 0;
    while (j < b.length) {
      if (a[i] === b[j]) { i++; j++; continue; }
      if (++edits > 1) return false;
      if (a.length === b.length) i++;
      j++;
    }
    return true;
  };
  const risky = /支付|付款|购买|订单|提交|重拍|重新拍照|删除|注销|退出|密码|验证码|确认|同意|授权|取消|放弃|pay|submit|delete|signout/i;
  const wanted = norm(spec.text);
  const aliases = (spec.aliases ?? []).map(norm);
  const choices = nodes.map((node, index) => ({ node, index, label: norm(node.label || node.name || node.description) }))
    .filter(({ node, label }) => node.visible !== false && node.enabled !== false && node.clickable !== false &&
      (!spec.roles || spec.roles.includes(node.role)) && (!spec.scope || node.scope === spec.scope) &&
      (!spec.page || node.page === spec.page) && (spec.readOnly || !risky.test([label, node.name, node.description].map(norm).join(' '))));
  const layers = [
    ['verified', c => spec.verified && c.node.signature === spec.verified],
    ['identifier', c => spec.identifier && c.node.identifier === spec.identifier],
    ['text', c => wanted && c.label === wanted],
    ['alias', c => c.label && aliases.includes(c.label)],
    ['fuzzy', c => spec.fuzzy && !risky.test(wanted) && !/\d/.test(c.label + wanted) &&
      !/不|未|无|禁|否|勿/.test(c.label) && oneEdit(c.label, wanted)],
  ];
  for (const [method, match] of layers) {
    const found = choices.filter(match);
    if (!found.length) continue;
    if (found.length === 1) return { index: found[0].index, method };
    const near = found.filter(c => c.node.near === true);
    return near.length === 1 ? { index: near[0].index, method: 'anchor' } : { ambiguous: true };
  }
  if (spec.allowUnnamed && spec.scope) {
    const near = choices.filter(c => !c.label && c.node.near === true);
    if (near.length === 1) return { index: near[0].index, method: 'anchor' };
    if (near.length > 1) return { ambiguous: true };
  }
  return {};
}

// Only navigation labels in this dictionary may use historical synonyms in MCP replay.
const names = {
  learning: ['学习', '学习中心', '我的学习'],
  courses: ['全部课程', '所有课程', '查看全部课程'],
  explanation: ['播放视频讲解', '去看讲解', '视频讲解', '观看讲解'],
  dismiss: ['关闭', '关闭弹窗', '关闭提示'],
};
export const navigationName = text => Object.keys(names).find(k => names[k].includes(text));
export const navigationSpec = key => {
  const [text, ...aliases] = Object.hasOwn(names, key) ? names[key] : [];
  return { text, aliases };
};
