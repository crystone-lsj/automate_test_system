import { createServer, createConnection } from 'node:net';
import { randomBytes } from 'node:crypto';
import { createInterface } from 'node:readline';
import { once } from 'node:events';
import { chmod, mkdtemp, readFile, rm, writeFile } from 'node:fs/promises';
import { join } from 'node:path';

// One persistent socket per owner. The terminal can only lend its driver while idle.
export async function lendDevice(tools, acquire) {
  const directory = await mkdtemp('/tmp/ios-test-');
  await chmod(directory,0o700);
  const socket = join(directory,'bridge.sock');
  const file = join(tools,'mcp-session.json');
  const token = randomBytes(32).toString('hex');
  let owner, idle=false, busy=false, closing=false;
  const clients=new Set();
  const server=createServer(client=>{
    clients.add(client);
    client.on('error',()=>client.destroy());
    client.setTimeout(5000,()=>client.destroy());
    let controls;
    const lines=createInterface({input:client});
    client.on('close',()=>{clients.delete(client);lines.close();if(owner===client && !busy) owner=undefined;});
    lines.on('line',async line=>{
      const reply = value => { if (!client.destroyed) client.write(JSON.stringify(value)+'\n'); };
      try {
        if (line.length>4096 || closing) throw new Error('无效请求');
        const {name,args,secret}=JSON.parse(line);
        if (secret!==token || !idle) throw new Error('请等当前用例结束，终端停留在用例选择菜单后再连接。');
        if (name==='attach_test_session') {
          if (owner) throw new Error('设备正由其他客户端控制');
          controls=acquire();
          owner=client;
          client.setTimeout(300000);
          reply({attached:true,trace:controls.trace});
          return;
        }
        if (owner!==client || busy) throw new Error('当前连接无设备控制权或设备正忙');
        if (name==='end_test_session') {
          owner=undefined;
          reply({released:true});client.end();return;
        }
        busy=true;
        try {reply(await controls.invoke(name,args));}
        finally {busy=false;if(client.destroyed)owner=undefined;}
      } catch(error) {reply({error:error.message});}
    });
  });
  try {
    server.listen(socket);await once(server,'listening');
    await writeFile(file,JSON.stringify({socket,token}),{mode:0o600});
  } catch(error) {server.close();await rm(directory,{recursive:true,force:true});throw error;}
  return {
    ready() { idle=true; },
    resume() { if (owner) return false;idle=false;return true; },
    async close() {
      closing=true;
      for (const c of clients) c.destroy();
      await new Promise(done=>server.close(done));
      await rm(file,{force:true});await rm(directory,{recursive:true,force:true});
    },
  };
}

export async function attachDevice(tools) {
  let user;
  try {user=JSON.parse(await readFile(join(tools,'mcp-session.json'),'utf8'));}
  catch {throw new Error('没有新版交互会话。先从启动器跑一条用例并停在菜单，或使用 start_test_session。');}
  const client=createConnection(user.socket);
  await once(client,'connect');
  const lines=createInterface({input:client});
  const entries=lines[Symbol.asyncIterator]();
  client.on('error',()=>client.destroy());
  async function invoke(name,args={}) {
    if (client.destroyed) throw new Error('连接已释放，请重新接入');
    client.write(JSON.stringify({name,args,secret:user.token})+'\n');
    const {value,done}=await entries.next();
    if(done) throw new Error('终端已关闭会话');
    const result=JSON.parse(value);
    if(result.error) throw new Error(result.error);
    return result;
  }
  try {
    const info=await invoke('attach_test_session');
    return {info,invoke,close:async()=>{try {if(!client.destroyed) await invoke('end_test_session');}finally {client.destroy();}}};
  } catch(error){client.destroy();throw error;}
}
