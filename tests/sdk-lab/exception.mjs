// Real SDK/CLI and stdio MCP, local deterministic model. No device, gateway or credentials.
import assert from 'node:assert/strict';
import { loadCodex } from '../../agent/sdk-runtime.mjs';
import { loopback } from './loopback.mjs';
import { createTakeover } from '../../agent/takeover.mjs';
import { exclusiveDevice } from '../../agent/device.mjs';
const Codex=await loadCodex();
let evidenceSeen=false;
const server=await loopback((data,index)=>{
  const payload=JSON.stringify(data.input);
  assert.doesNotMatch(payload,/secret-fixture|13800138000/);
  if (index===1) return {code:`text(JSON.stringify(await tools.mcp__ios_recovery__observe({})))`};
  if (index===2) {
    const revision=Number(payload.match(/revision[^0-9]{0,22}(\d+)/)?.[1]);
    assert.ok(revision);assert.match(payload,/topic-unrecognized/);assert.match(payload,/wrong-answer/);
    evidenceSeen=true;
    return {code:`text(JSON.stringify(await tools.mcp__ios_recovery__act({revision:${revision},action:'business-mismatch'})))`};
  }
  return {text:'OK'};
});
class LocalSDK extends Codex {
  constructor(options) {
    options.config.model_providers.test_gateway.base_url=server.url;
    super(options);
  }
}
try {
  const agent=createTakeover({id:'hw-06',caseRepo:'.',lease:exclusiveDevice(),remaining:n=>n,
    config:{key:'synthetic',baseUrl:'https://offline.invalid/v1',model:'gpt-6-sol',mode:'sdk',Codex:LocalSDK},
    observe:async()=>({summary:{kind:'dialog',surface:'native',page:'exploration',actions:[]}})});
  const error=Object.assign(Error('secret-fixture 13800138000'),{code:'HW_TOPIC_UNRECOGNIZED'});
  assert.equal(await agent.exception(error),false);
  const report=await agent.finish();
  assert.ok(evidenceSeen);assert.equal(report.diagnostics[0].suggestion,'business-mismatch');
  assert.equal(report.calls,1);assert.equal(report.restored,0);assert.equal(report.records.length,0);
  console.log('PASS SDK/CLI -> MCP read-only diagnosis -> original failure preserved');
} finally {server.close();}
