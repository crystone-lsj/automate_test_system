import { createServer } from 'node:http';
import { once } from 'node:events';

// Deterministic local Responses transport. The real SDK starts the real CLI and MCP.
export async function loopback(next) {
  let counter=0;
  const server=createServer(async (req,res)=>{
    if(!req.url.endsWith('/responses'))return res.writeHead(404).end();
    try {
      let body='';for await(const part of req) body+=part;
      const data=JSON.parse(body);
      const id=`resp_${++counter}`;
      const step=next(data,counter);
      const item=step.code?{type:'custom_tool_call',namespace:'functions',name:'exec',input:step.code,call_id:`call_${counter}`,id:`ctc_${counter}`,status:'completed'}:step.tool?{type:'function_call',name:step.tool,arguments:JSON.stringify(step.args??{}),call_id:`call_${counter}`,id:`fc_${counter}`,status:'completed'}:
        {type:'message',role:'assistant',id:`msg_${counter}`,status:'completed',content:[{type:'output_text',text:step.text??'OK',annotations:[]}]};
      res.writeHead(200,{'Content-Type':'text/event-stream','Cache-Control':'no-cache'});
      const send=(type,fields)=>res.write(`event: ${type}\ndata: ${JSON.stringify({type,...fields})}\n\n`);
      send('response.created',{response:{id,status:'in_progress',output:[]}});
      send('response.output_item.added',{output_index:0,item:{...item,status:'in_progress'}});
      send('response.output_item.done',{output_index:0,item});
      send('response.completed',{response:{id,status:'completed',output:[item],usage:{input_tokens:1,output_tokens:1,total_tokens:2}}});res.end();
    } catch(error) {console.error(error.message);res.writeHead(400).end();}
  });
  server.listen(0,'127.0.0.1');await once(server,'listening');
  return {url:`http://127.0.0.1:${server.address().port}/v1`,close(){server.close();server.closeAllConnections();}};
}
