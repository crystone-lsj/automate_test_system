// Platform implementations own locator resolution. A trace never names an arbitrary JS method.
export function deviceAdapter(platform, operations) {
  if (!['ios', 'android', 'harmony'].includes(platform)) throw Error('未知设备平台');
  const actions = new Map(Object.entries(operations));
  return {
    platform,
    supports: name => typeof actions.get(name) === 'function',
    async execute(name, args = {}) {
      const operation = actions.get(name);
      if (typeof operation !== 'function') throw Error(`当前设备不支持 ${name}`);
      return operation(args);
    },
  };
}
