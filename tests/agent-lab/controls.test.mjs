import test from 'node:test';
import assert from 'node:assert/strict';
import {permission,hintFor,signature,targetFor} from './controls.mjs';
const row={role:'button',label:'去结算',effect:'checkout',x:10,y:10,w:50,h:30};
test('no order submission, payment or deletion from a button, card or checkbox',()=>{
  for(const label of ['立即支付 ¥12','确认付款','立即付款','确认报名','删除课程','提交订单','支付密码','保存地址']){
    assert.equal(permission({label,card:true,check:true},'web'),undefined);
  }
  assert.equal(permission(row,'web'),'checkout');
  assert.equal(permission({...row,disabled:true},'web'),undefined);
});
test('point must resolve to one authorized control',()=>{
  assert.equal(targetFor('point:20:20',[row]),row);
  assert.equal(targetFor('point:10:10',[row,row]),undefined);
  assert.equal(targetFor('point:234:111',[row]),undefined);
});
test('suggestions rebind to current control only, with no authority to add again',()=>{
  const prior=[{effect:'checkout',surface:'web',target:signature(row)}];
  const hint=rows=>hintFor({surface:'web',rows},prior);
  assert.equal(hint([row]).id,0);assert.equal(hint([row,row]),undefined);
  assert.equal(hint([{...row,selected:true}]),undefined);
  assert.equal(hint([{...row,effect:'add'}]),undefined);
  assert.equal(hintFor({surface:'native',rows:[row]},prior),undefined);
});
