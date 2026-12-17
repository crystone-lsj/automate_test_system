import {setTimeout as delay} from 'node:timers/promises';

// Use the original Appium session as a queue fence before observing an aborted
// command. Never clear the timeout marker on a stale or different foreground app.
export async function reviewLogin({read,parse,applied,bundleId,clock=Date.now,sleep=delay}){
  const end=clock()+15000;
  const get=async(route,body)=>{
    const left=end-clock();
    if(left<=0)throw Error('登录复核超时');
    return read(route,body,Math.min(left,8000));
  };
  if(await get('/context')!=='NATIVE_APP')return;
  do{
    const app=await get('/execute/sync',{script:'mobile: activeAppInfo',args:[{}]});
    if(app?.bundleId!==bundleId)return;
    const state=await parse(await get('/source'));
    if(applied(state))return state;
    if(!state.form || end-clock()<400)return;
    await sleep(350);
  }while(clock()<end);
}
