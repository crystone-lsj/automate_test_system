// The runner owns a single scheduler across cases. Charge actual completed turns,
// including diagnostics, before admitting another one. SDK usage arrives at turn end.
export function aiScheduler(value=process.env.IOS_AGENT_TOKEN_BUDGET) {
  const limit=value==null || value===''?null:Number(value);
  if(limit!==null && (!Number.isSafeInteger(limit)||limit<0))throw Error('IOS_AGENT_TOKEN_BUDGET 必须是非负整数');
  const seen=new Set();
  let tokens=0, avoided=0, unknown=0, calls=0;
  return {
    avoid(){avoided++;},
    admit(key) {
      if(limit!==null && tokens>=limit)return '整套回归 Token 预算已用尽';
      if(key && seen.has(key)){avoided++;return '同一现场本轮已诊断，跳过重复联网';}
      if(key)seen.add(key);
      calls++;
    },
    charge(usage){if(Number.isSafeInteger(usage)&&usage>=0)tokens+=usage;else unknown++;},
    summary:()=>({limit,tokens,calls,avoided,unknown}),
  };
}
