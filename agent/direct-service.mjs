import {Worker,workerData,parentPort,isMainThread,MessageChannel} from 'node:worker_threads';
import {createServer} from 'node:http';
import {randomBytes} from 'node:crypto';
import {once} from 'node:events';
import {chmod} from 'node:fs/promises';
import {directDevice} from './direct-device.mjs';

// The MCP subprocess connects to this temporary device endpoint directly.
// A separate port can request a boolean from the original read-only predicate.
// No device commands, selectors or raw results pass through this port.
export async function startDirectService(descriptor,workerURL=new URL(import.meta.url)){
  const socket=`/tmp/ios-direct-${randomBytes(16).toString('hex')}.sock`;
  const token=randomBytes(32).toString('hex');
  const {probe,...settings}=descriptor;
  const ports=probe?new MessageChannel():undefined;
  const worker=new Worker(workerURL,{workerData:{socket,token,descriptor:settings,port:ports?.port2},
    transferList:ports?[ports.port2]:[],execArgv:[]});
  let checking;
  if(ports)ports.port1.on('message',async destinationOnly=>{
    checking=Promise.resolve().then(()=>probe(destinationOnly===true)).catch(()=>false);
    ports.port1.postMessage(await checking);
  });
  function receive(){
    return new Promise((resolve,reject)=>{
      const timer=setTimeout(()=>fail(Error('真机交接超时')),20000);
      function cleanup(){clearTimeout(timer);worker.off('error',fail);worker.off('exit',exit);worker.off('message',accept);}
      function fail(e){cleanup();reject(e);}
      function exit(){fail(Error('设备服务意外退出'));}
      function accept(data){cleanup();resolve(data);}
      worker.once('error',fail).once('message',accept).once('exit',exit);
    });
  }
  worker.on('error',()=>{});
  try{await receive();}catch(error){ports?.port1.close();await worker.terminate();throw error;}
  return {endpoint:{socket,token},async canContinue(){
    const result=receive();worker.postMessage('progress');return await result;
  },async progress(){
    const result=receive();worker.postMessage('state');return await result;
  },async close(){
    try{const result=receive();worker.postMessage('close');return await result;}
    finally{ports?.port1.close();await worker.terminate();await checking;}
  }};
}
if(!isMainThread && workerData?.descriptor){
  const {socket,token,descriptor,port}=workerData;
  if(port)descriptor.probe=async destinationOnly=>{
    const response=once(port,'message');port.postMessage(destinationOnly===true);return (await response)[0];
  };
  const device=directDevice(descriptor);
  await device.start();
  let closing=false,active;
  const server=createServer(async(req,res)=>{
    const send=obj=>res.end(JSON.stringify(obj));
    if(req.method!=='POST'||req.url!=='/tool'||req.headers.authorization!==`Bearer ${token}`)return send({error:'invalid lease'});
    try{
      let input='';for await(const chunk of req){input+=chunk;if(input.length>2048)throw Error();}
      const {name,args}=JSON.parse(input);
      if(closing || active)return send({error:'busy or expired'});
      const task=active=device.call(name,args);
      try{send(await task);}finally{active=undefined;}
    }catch{send({error:'设备工具执行失败'});}
  });
  server.listen(socket);await once(server,'listening');await chmod(socket,0o600);
  parentPort.on('message',async message=>{
    if(message==='progress')return parentPort.postMessage(!active && !closing && device.canContinue());
    if(message==='state')return parentPort.postMessage(!active && !closing ? device.progress():undefined);
    closing=true;server.close();server.closeAllConnections();await active?.catch(()=>{});
    parentPort.postMessage(await device.finish());
  });
  parentPort.postMessage('ready');
}
