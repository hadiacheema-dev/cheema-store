import test from 'node:test';
import assert from 'node:assert/strict';
import {code128} from './receiptBarcode.js';
import {categoryFor,gramsFrom,kgFrom,per100g,perKg,soldInGrams,stepGrams,stepQuantity,weightText} from './posTerminalModel.js';

test('Code 128 uses set B, a weighted checksum, stop and ten-module quiet zones',()=>{
  const result=code128('CS-1-123');
  assert.deepEqual(result.symbols,[104,35,51,13,17,13,17,18,19,72,106]);
  assert.equal(result.bits.slice(0,21),'000000000011010010000');
  assert.equal(result.bits.slice(-23),'11000111010110000000000');
  assert.equal(result.bits.length,(result.symbols.length-1)*11+13+20);
  assert.throws(()=>code128('رسید'));
  assert.throws(()=>code128(''));
});
test('plus and minus change the quantity by one',()=>{
  assert.equal(stepQuantity('9',1),'10');
  assert.equal(stepQuantity('0.25',1),'1.25');
  assert.equal(stepQuantity('0.25',-1),'0');
});
test('category tiles use the recorded category, never invented product names or stock',()=>{
  assert.equal(categoryFor({category:'Rice'}),'rice');
  assert.equal(categoryFor({category:'دالیں'}),'daal');
  assert.equal(categoryFor({name:'Rice',category:'Uncategorized'}),'other');
});
test('loose spices are typed in grams and kept as exact kg',()=>{
  const spice={category:'Ground Spices',product_type:'WEIGHT_OR_VOLUME',unit:'kg'};
  assert.equal(soldInGrams(spice),true);
  assert.equal(soldInGrams({...spice,category:'Packaged Masala',product_type:'PACKAGED',unit:'packet'}),false);
  assert.equal(soldInGrams({...spice,category:'Pulses'}),false);
  for(const category of ['Dry Fruits','Tea'])assert.equal(soldInGrams({...spice,category}),true);
  assert.equal(soldInGrams({...spice,category:'Grocery',name:'Kasuri Methi'}),true);
  assert.equal(per100g('1400.00'),140);assert.equal(perKg('140'),'1400.00');assert.equal(perKg('114.85'),'1148.50');assert.equal(perKg('abc'),'abc');
  for(let grams=1;grams<3000;grams++){const kg=kgFrom(grams);assert.match(kg,/^\d+(\.\d{1,3})?$/);assert.equal(gramsFrom(kg),String(grams));}
  assert.equal(kgFrom('250'),'0.25');assert.equal(kgFrom(''),'');assert.equal(kgFrom('1.5g'),'0.015');
  assert.equal(stepGrams('0.1',50),'0.15');assert.equal(stepGrams('',50),'0.05');assert.equal(stepGrams('0.05',-100),'0');
  assert.equal(weightText('0.100'),'100 g');assert.equal(weightText('1.250'),'1.25 kg');
});
