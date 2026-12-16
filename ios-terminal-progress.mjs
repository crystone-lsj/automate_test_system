// Use the same order and case codes as the interactive menu. A failed setup or
// missing fixture still belongs to the case that was about to run.
export function terminalProgress({log=console.log,clean=String}={}) {
  let active;
  const line=value=>clean(value).replace(/[\u0000-\u001f\u007f]/g,' ').trim();
  const number=value=>String(value).padStart(2,'0');
  function start(testCase,cases,attempt=1) {
    const index=cases.findIndex(item=>item.id===testCase.id);
    const order=index<0?'单条':`${number(index+1)}/${number(cases.length)}`;
    const code=testCase.id.toUpperCase();
    const title=testCase.title.startsWith(`${code} `)?testCase.title.slice(code.length+1):testCase.title;
    const tag=`[${order}] [${code}]`;
    active={tag,count:0,title:testCase.title};
    log(`\n${tag} ${line(title)}${attempt>1?`（第 ${attempt} 次）`:''}`);
  }
  function step(label) {
    if(!active || !label || label===active.title || label===active.last)return;
    active.last=label;
    log(`  ${active.tag} 步骤 ${number(++active.count)} · ${line(label)}`);
  }
  function end(result) {
    if(!active)return;
    log(`${active.tag} ${result} · 共 ${active.count} 个步骤`);
    active=undefined;
  }
  function activity(message){
    const tag=active?`${active.tag} 步骤 ${number(active.count)} · `:'';
    log(`  ${tag}${line(message)}`);
  }
  return {start,step,end,activity};
}
