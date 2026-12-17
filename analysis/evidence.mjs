import {createHmac,randomBytes} from 'node:crypto';
const parse=s=>{try{return JSON.parse(s);}catch{return null;}};
const safeId=v=>typeof v==='string'&&/^[a-zA-Z][\w-]{0,65}$/.test(v)?v:undefined;
const names=/PaymentType|PlaceOrder|OrderList|GetOrderList|paymentOptions|homework|submitHomework|payCancel|refreshDropdown|networkError|JavaScriptError|bridgeError/i;
// No raw body, parameters, user data, headers or log messages leave this reader.
export function evidenceReader(){
  const salt=randomBytes(32);
  const key=value=>createHmac('sha256',salt).update(String(value)).digest('hex').slice(0,16);
  function summarize(item){
    if(!item||typeof item!=='object')return;
    const res=item.response??item;
    const body=res.content?.text?parse(res.content.encoding==='base64'?Buffer.from(res.content.text,'base64').toString():res.content.text):res.body??res;
    const tags=[item.operation,item.event,item.request?.url,item.request?.postData?.text,item.message].join(' ');
    const fields={},orders=new Set();let visited=0;
    function walk(v,depth=0){
      if(!v || depth>9 || typeof v!=='object'||++visited>4000)return;
      for(const [k,value] of Object.entries(v)){
        if(['showWxpay','showAlipay','success','hasMore'].includes(k)&&typeof value==='boolean')fields[k]=value;
        if(['code','status','pageNum','total'].includes(k)&&Number.isSafeInteger(value))fields[k]=value;
        if(/^(orderId|orderNo|orderNumber)$/i.test(k)&&['number','string'].includes(typeof value)&&String(value).length)orders.add(key(value));
        if(k==='appendData'&&typeof value==='string')walk(parse(value),depth+1);else if(typeof value==='object')walk(value,depth+1);
      }
    }
    walk(body);
    const op=tags.match(names)?.[0]??('showWxpay' in fields||'showAlipay' in fields?'PaymentType':undefined);
    if(!op)return;
    const time=Date.parse(item.startedDateTime??item.timestamp);
    return {operation:op,at:Number.isFinite(time)?new Date(time).toISOString():undefined,caseId:safeId(item.caseId),stepId:safeId(item.stepId),
      http:Number.isInteger(res.status)?res.status:undefined,fields,orders:[...orders].slice(0,30)};
  }
  const read=(text,kind)=>{
    const root=parse(text);const rows=root?.log?.entries??(Array.isArray(root)?root:root?[root]:text.split('\n').map(line=>parse(line)??{message:line}));
    return rows.map(summarize).filter(Boolean).map(e=>({...e,kind}));
  };
  read.orderKey=key;
  return read;
}
