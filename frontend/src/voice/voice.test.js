import test from 'node:test';
import assert from 'node:assert/strict';
import {billQuantity,understand} from './voiceModel.js';
const kg=(id,name,name_urdu,category)=>({id,name,name_urdu,category,unit:'kg',product_type:'WEIGHT_OR_VOLUME'});
const shelf=[kg(1,'Wheat','گندم','Chakki and Flour'),kg(2,'Chakki Atta','چکی کا آٹا','Chakki and Flour'),kg(3,'Sugar','چینی','Other Products'),
  kg(4,'Sabut Lal Mirch','ثابت لال مرچ','Whole Spices'),kg(5,'Lal Mirch Powder','لال مرچ پاؤڈر','Ground Spices'),kg(6,'Haldi Powder','ہلدی پاؤڈر','Ground Spices'),
  {id:7,name:'Shan Karahi Masala',name_urdu:'شان کڑاہی مصالحہ',category:'Packaged Masala',unit:'packet',product_type:'PACKAGED'}];
const ask=text=>understand(text,shelf);
const bill=text=>{const r=ask(text);return [r.kind,r.products?.map(p=>p.id),r.products&&billQuantity(r.products[0],r.value,r.unit)];};
test('items are added in exact kg from English, Roman Urdu and Urdu',()=>{
  assert.deepEqual(bill('add 100 gram haldi'),['add',[6],'0.1']);
  assert.deepEqual(bill('5 kilo chakki atta'),['add',[2],'5']);
  assert.deepEqual(bill('do kilo chini'),['add',[3],'2']);
  assert.deepEqual(bill('دو کلو چینی'),['add',[3],'2']);
  assert.deepEqual(bill('ڈھائی سو گرام ہلدی'),['add',[6],'0.25']);
  assert.deepEqual(bill('۱۰۰ گرام ہلدی'),['add',[6],'0.1']);
  assert.deepEqual(bill('half kg sugar'),['add',[3],'0.5']);
  assert.deepEqual(bill('two packets karahi masala'),['add',[7],'2']);
  assert.equal(billQuantity(shelf[6],100,'g'),null);
});
test('an unclear item offers a choice instead of guessing',()=>assert.deepEqual(ask('100 gram lal mirch').products.map(p=>p.id),[4,5]));
test('questions, pages and help',()=>{
  assert.equal(ask('what is the price of sugar').kind,'price');
  assert.equal(ask('چینی کی قیمت').kind,'price');
  assert.equal(ask('how much sugar is left').kind,'stock');
  assert.equal(ask('open receipts').path,'/receipts');
  assert.equal(ask('how do I make a udhaar sale').topic,'udhaar');
  assert.equal(ask('hello there').kind,'unknown');
});
test('owner matters are refused or passed on, never acted on',()=>{
  for(const text of ['show profit','آج کا منافع','open reports','salary of Usman','cost of sugar','change my password'])assert.equal(ask(text).kind,'owner-only',text);
  assert.equal(ask('change price of sugar to 200').kind,'tell-owner');
  assert.equal(ask('چینی کی قیمت بدلو').kind,'tell-owner');
  assert.equal(ask('the printer is not working').kind,'tell-owner');
});
