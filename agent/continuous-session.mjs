import {sdkSession} from './provider.mjs';

// One lazy SDK thread per suite. A borrower owns its tool channel, never the
// thread. In particular a failing case cannot close the next case's planner.
export function continuousSession(config,create=sdkSession){
  let ready,closed=false;
  function get(){
    if(closed)throw Error('主 Agent 会话已结束');
    return ready??=create({...config,unified:true}).catch(error=>{ready=undefined;throw error;});
  }
  async function connect({device}={}){
    const session=await get();
    return {close:async()=>{},
      direct:session.runDevice && (input=>session.runDevice(input)),
      decide:input=>session.decide(input),
      run:input=>session.runDevice({...input,device})};
  }
  return {connect,async close(){if(!closed){closed=true;await (await ready)?.close();}}};
}
