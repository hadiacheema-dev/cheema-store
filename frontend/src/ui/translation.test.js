import test from 'node:test';
import assert from 'node:assert/strict';
import {translate} from './translation.js';

test('everyday English and Urdu labels resolve without changing source values',()=>{
  for(const value of ['Cash','JazzCash','EasyPaisa','Bank transfer','Split Payment','Udhaar','Receive Payment','Expected cash','Actual counted cash','Total sales']){
    assert.match(translate(value,'ur'),/[\u0600-\u06ff]/);
    assert.equal(translate(value,'en'),value);
  }
});
test('enum labels and bilingual messages match while original identifiers stay intact',()=>{
  const original={method:'BANK_TRANSFER',status:'PENDING_VERIFICATION',quantity:'1.250'};
  assert.match(translate(original.method,'ur'),/[\u0600-\u06ff]/);
  assert.match(translate(original.status,'ur'),/[\u0600-\u06ff]/);
  assert.equal(translate('Cash received (PKR) · وصول رقم','ur').trim(),'ملی ہوئی رقم');
  assert.deepEqual(original,{method:'BANK_TRANSFER',status:'PENDING_VERIFICATION',quantity:'1.250'});
});
test('financial amounts, unknown business names and non-text children pass through intact',()=>{
  for(const value of ['PKR 3,253.09','-12345678901234567890.01','29-1234567','Muhammad Yousaf','Cheema Atta Chakki & Store',null,0,42])assert.equal(translate(value,'ur'),value);
  const child={type:'span',props:{children:'Home'}};
  assert.equal(translate(child,'ur'),child);
});
test('multiline captions and surrounding separators retain readable spacing',()=>{
  assert.equal(translate('\n Cash \n','ur'),'\n نقد \n');
  assert.match(translate(' / Remaining salary ','ur'),/باقی تنخواہ/);
  assert.equal(translate('Unknown product name','ur'),'Unknown product name');
});
test('stock and price messages keep the affected product name',()=>{
  assert.match(translate('There is not enough Basmati Rice in stock.','ur'),/^Basmati Rice.*اسٹاک/);
  assert.match(translate('Review the current price for Daal Mash before confirming.','ur'),/Daal Mash.*قیمت/);
});
