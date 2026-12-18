import { orderTab,commerceEntry } from '../ios-mcp-device.mjs';
export const sensitive = /去结算|取消订单|确认订单|添加选课单|加入选课单|诊断后|新增|修改|移除|签订|退款|购买|缴费|退费|报名|开通|订阅|兑换|领取|清空|解绑|更换|切换学员|切换学生|相机|拍摄|快门|照片|录像|录音|提交|重拍|拍照|支付|转账|扣款|付款|购买|下单|充值|删除|退出|注销|验证码|授权|登录|绑定|同意|隐私|密码|发送|保存|发布|上传|确认|确定|submit|retake|buy|pay|delete|confirm|sign\s*(out|in)|password|allow|send|upload|\[已隐藏\]/i;
const prohibited=/付款码|支付密码|密码|验证码|删除|注销|转账|扣款|取消订单|实际付款|delete|password|transfer/i;
const writes=/管理已选|签约|操作订单|放弃|清空|重置|兑换|预约|投票|发送|邀请|参与|编辑|清除|领取|申请|分享|转发|添加|加购|更改|移除|退课|退班|转班|取消报名|subscribe|remove|purchase|placeorder|erase|logout/i;
const choices=/^(微信支付|支付宝支付|选择该地址|选用该券)$/;
export function actionPolicy({label='',context='',dialog=false,role='',search=false}, grants=[]) {
  const text=`${label} ${context}`.normalize('NFKC').replace(/[\s\u200b-\u200d\ufeff]/g,'');
  if(!label && !search || prohibited.test(text) || /\d{6,}|切换账号|学生管理|学员管理/.test(text))return {level:4,allowed:false};
  if(!dialog && (!context || context===label) && (orderTab(label)||commerceEntry(label)))return {level:1,allowed:true};
  if(choices.test(label))return {level:2,allowed:!dialog && !context && /^(radio|RadioButton)$/.test(role) && grants.includes(label)};
  if(writes.test(text)||sensitive.test(text))return {level:3,allowed:false};
  return {level:1,allowed:true};
}
