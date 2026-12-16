import {readFile,writeFile,mkdir} from 'node:fs/promises';
import {join,resolve} from 'node:path';
const [first,visual,repeat]=process.argv.slice(2);
const names={navigate:'进入购物车',checkout:'去结算',toggle:'切换勾选',wait:'等待加载',down:'向下滚动',up:'向上滚动',done:'结束并独立复核'};
const get=async dir=>{
  if(!/^(agent-visual|visual-only)-[a-zA-Z0-9]{6}$/.test(dir))throw Error('验收目录编号无效');
  return JSON.parse(await readFile(resolve('reports',dir,'result.json'),'utf8'));
};
const dir=resolve('reports',repeat);
const a=await get(first),b=await get(repeat),v=await get(visual);
const checkNames={cart:'购物车',checkout:'结算',order:'确认订单页',positive:'正金额',enabled:'支付按钮可用',channel:'渠道已选中',agreed:'协议已勾选',sawChannel:'已观察到选中渠道'};
function cards(data,path){
 return `<p>${Object.entries(data.checks??{}).map(([k,ok])=>`${ok?'✓':'×'} ${checkNames[k]??''}`).join('　')}</p><div>${data.events.map(e=>`<figure><a href="../${path}/${e.n}.jpg"><img src="../${path}/${e.n}.jpg"></a><figcaption>${e.n} · ${e.surface==='web'?'H5':'原生'}　${names[e.effect??e.action]??'其他'} ${e.reused?'· 复用':''}</figcaption></figure>`).join('')}</div><a href="../${path}/result.json">查看原始记录</a>`;
}
await writeFile(join(dir,'index.html'),`<!doctype html><html lang="zh"><meta charset="UTF-8"><meta name="viewport" content="width=device-width,initial-scale=1"><title>5.1 和 5.2 真机实验</title><style>body{max-width:1050px;padding:3vw;margin:auto;color:#132842;background:#f2f6fa;font:16px/1.8 system-ui}h2{margin:2em 0 .35em}div{display:grid;grid-template-columns:repeat(auto-fit,minmax(240px,1fr));gap:14px}figure{background:white;border-radius:14px;margin:0;padding:14px}img{width:100%}b,a{color:#086859}</style>
<h1>Agent 主导测试 · 独立真机实验</h1>iPad · 真实模型 · Codex SDK + MCP · 仅验证支付前流程
<h2>5.1　首次执行 · ${a.verified?'通过':'未通过'}</h2>未加载历史路径。选课单已有付费课程。第一轮只核对渠道选中状态，未要求滚动到支付区域。${cards(a,first)}
<h2>5.2　纯视觉定位 · ${v.filter(x=>x.verified).length} / ${v.length}</h2>隔离 H5 页面随机显示橙色目标。模型仅根据截图给出千分比坐标，设备端限制在实验区域内执行。<div>${v.map(e=>`<figure><img src="../${visual}/${e.round}.png"><figcaption>${e.verified?'✓':'×'} 第 ${e.round+1} 轮 · ${/^point:\d+:\d+$/.test(e.action)?e.action:'未命中'}</figcaption></figure>`).join('')}</div><a href="../${visual}/result.json">查看纯视觉记录</a>
<h2>复用与调整 · ${b.verified?'通过':'未通过'}</h2>Agent 采纳了 ${b.events.filter(e=>e.reused).length} 次历史建议。第二轮额外要求选中的支付渠道在视口可见。${cards(b,repeat)}
<h2>验证范围</h2>本单只展示支付宝，有优惠券入口。未新增课程、下单或付款。未验证空选课单、其他支付渠道、实际支付跳转和跨业务迁移。截图为每次决策前的画面。原始记录中各轮 usage 为 SDK 返回快照，不将多轮快照相加作为账单。</html>`);
