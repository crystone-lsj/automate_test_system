// Same account and startup as parent-payment. No business cases or checkout tools.
import {mkdir,mkdtemp,writeFile,readFile,rmdir} from 'node:fs/promises';
import {resolve,join} from 'node:path';
import {spawn} from 'node:child_process';
import {once} from 'node:events';
const base=new URL('../../学什么测试用例仓库/',import.meta.url);
const dir=await mkdtemp(resolve('reports/parent-startup-'));
const lock=resolve('.ios-smoke-tools/one-click.lock');
console.log(dir);
const inject=process.argv.includes('--simulate-late-password');
await writeFile(join(dir,'app.mjs'),inject?`import {createApp as create} from '${base}app.mjs';
export function createApp(opts){
  let secureId, injected=false;
  const request=Object.assign(async(method,path,body,timeout)=>{
    const response=await opts.request(method,path,body,timeout);
    if(path==='/elements' && body.value?.includes('SecureTextField'))secureId=response[0]?.['element-6066-11e4-a52e-4f735466cecf'];
    if(secureId && path==='/element/'+secureId+'/value'){
      if(injected)throw Error('重复输入密码');
      injected=true;console.log('[专项模拟] 密码已发送，模拟响应超时');
      throw new DOMException('simulated timeout','TimeoutError');
    }
    return response;
  },opts.request);
  return create({...opts,firstStudent:true,request});
}`:`export {createApp} from '${base}app.mjs';`);
await writeFile(join(dir,'suites.mjs'),`import startup from '${base}cases/ios-startup.mjs';
import parent from '${base}cases/parent-payment.mjs';
export const startupCase={...startup,account:parent.cases[0].account};
export const suites=[{id:'parent-payment',title:'家长缴费登录专项${inject?'（模拟密码响应超时）':''}',cases:[startupCase]}];`);
await mkdir(lock);
try{
  const file=join(dir,'ios-smoke.xml');
  const child=spawn(process.execPath,['ios-ipa-smoke.mjs','--installed'],{stdio:'inherit',env:{...process.env,IOS_TEST_SUITE:'parent-payment',IOS_CODEX_MODE:'agent',IOS_TEST_CASE_REPO:dir,IOS_SMOKE_REPORT_PATH:file}});
  const [code]=await once(child,'exit');process.exitCode=code??1;
  const report=spawn('python3',['ios-report.py',file,join(dir,'index.html'),'iPad 已安装版本',String(process.exitCode)],{stdio:'inherit'});
  await once(report,'exit');
  if(inject && !code && !(await readFile(file,'utf8')).includes('script:resume-password'))throw Error('本次未触发密码响应超时复核');
}finally{await rmdir(lock);}
