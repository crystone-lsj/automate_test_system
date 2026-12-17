// Strategies are local readers. The model can request a registered strategy,
// never supply a verdict, executable predicate, coordinates or a write tool.
export function verificationSession({strategies,verify,record=()=>{}}){
  const methods=new Map(Object.entries(strategies));
  let last;
  return {
    actions:[...methods.keys()],
    async run(action){
      if(!methods.has(action))throw new Error('未授权的复核策略');
      const evidence=await methods.get(action)();
      const result=verify(evidence,last);
      if(!['PASS','FAIL','UNKNOWN'].includes(result.status))throw new Error('无效的断言结果');
      last=result;
      record({action,...result});
      return result;
    },
  };
}
