export const privateLine=()=>false;
export const protectedText=s=>/输入密码|支付密码|验证码登录|付款码|验证码已发送|人脸识别|拍照上传|未能识别到题目|正在提交/.test(s);
export function imageFilter({tools,work}){
  return async function render(raw,{aspect,mask=[],crop=null,assertion=false}){
    // The visual channel receives the original PNG. OCR is optional metadata;
    // no masking or protected-page rejection is performed here.
    return {image:raw,...(assertion?{lines:[]}:{})};
  };
}
