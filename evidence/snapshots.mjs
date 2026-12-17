// Per-case summaries only. Do not persist raw cards, transaction IDs, account
// data, or images. The original evidence remains in the local page object.
export function snapshots(){
  const history=[];
  function capture(stage,data){
    if(!/^[a-z][a-z-]{1,39}$/.test(stage))return;
    const summary={stage,at:Date.now()};
    for(const key of ['count','cents','moves','views','before','after']){
      if(Number.isSafeInteger(data[key]))summary[key]=data[key];
    }
    if(typeof data.complete==='boolean')summary.complete=data.complete;
    if(['支付宝支付','微信支付'].includes(data.channel))summary.channel=data.channel;
    if(/^[a-z-]{1,36}$/.test(data.reason??''))summary.reason=data.reason;
    history.push(summary);
  }
  return {capture,read:()=>structuredClone(history)};
}
