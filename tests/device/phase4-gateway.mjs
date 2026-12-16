import { layoutImage } from '../../agent/layout.mjs';
// Explicit paid connectivity check, using synthetic navigation states only.
import { sdkSession, responsesDecision } from '../../agent/provider.mjs';
import { readRecoveryConfig } from '../../ios-stall-recovery.mjs';
import assert from 'node:assert/strict';
const config = await readRecoveryConfig('.ios-smoke-tools');
assert.ok(config.key,'缺少网关配置');
const mode = process.argv[2] ?? 'sdk';
const started=Date.now();
const sdk = mode === 'sdk' ? await sdkSession({...config,diagnostic:console.log}) : undefined;
try {
  const previous=[];
  for(const action of ['dismiss-intro','open-learning']) {
    const summary={goal:'Reach learning tab. Dismiss any feature introduction first.',page:previous.length?'home':'intro',actions:[action],previous};
    const input={summary,image:process.env.IOS_AGENT_IMAGE==='1'?layoutImage([{x:0,y:0,width:100,height:120},{x:15,y:40,width:80,height:24,clickable:true}]):undefined,signal:AbortSignal.timeout(60000)};
    const result=sdk?await sdk.decide(input):await responsesDecision({...config,...input});
    console.log(mode,result.action,result.tokens,'tokens', Date.now()-started,'ms');
    assert.equal(result.action,action); previous.push(result.action);
  }
} catch (error) {
  console.error(String(error.message).replaceAll(config.key,'[redacted]').replace(/Bearer \S+/g,'Bearer [redacted]').slice(-650));process.exitCode=1;
} finally {await sdk?.close();}
