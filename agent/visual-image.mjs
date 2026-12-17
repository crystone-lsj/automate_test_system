import {spawn} from 'node:child_process';
import {once} from 'node:events';
import {join} from 'node:path';
import {fileURLToPath} from 'node:url';
import {localVision} from '../locator/vision.mjs';
const script=fileURLToPath(new URL('../locator/redact-frame.py',import.meta.url));
export const privateLine=s=>/\d{5,}|\d{3}[*•-]{2,}|收货|电话|手机|密码|登录|验证码|姓名|学员|家庭|住址|地址|小区|单元|老师|班主任|邮箱|联系人|账号|身份证|[网地]址|@|https?:|已隐藏|[a-z0-9_-]{20,}/i.test(String(s).replace(/\s/g,''));
export const protectedText=s=>/输入密码|支付密码|验证码登录|付款码|验证码已发送|人脸识别|拍照上传|未能识别到题目|正在提交/.test(s);
export function imageFilter({tools,work}){
  let pixels;
  const recognize=localVision({tools,work,screenshot:async()=>pixels});
  return async function render(raw,{aspect,mask=[],crop=null,assertion=false}){
    pixels=raw.toString('base64');
    let lines;
    try{lines=await recognize('ocr',{assertion});}finally{pixels=undefined;}
    if(!lines.length)throw Error('OCR unavailable');
    if(lines.some(l=>protectedText(l.label)))return {blocked:true};
    const boxes=lines.filter(l=>(privateLine(l.label) || assertion && /授课|姓名|订单号|教师|联系|学校|学号/.test(l.label))).map(l=>[0,l.y,1,l.height]);
    const child=spawn(join(tools,'vision/bin/python'),[script],{timeout:12000,stdio:['pipe','pipe','ignore']});
    const data=[];child.stdout.on('data',chunk=>data.push(chunk));child.stdin.on('error',()=>{});
    const done=once(child,'close');child.stdin.write(JSON.stringify({aspect,mask:[...mask,...boxes],crop})+'\n');child.stdin.end(raw);
    if((await done)[0]!==0 || !data.length)throw Error('redaction unavailable');
    return {image:Buffer.concat(data),...(assertion?{lines}:{})};
  };
}
