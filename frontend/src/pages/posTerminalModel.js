export const categories=[
  ['atta','Atta','آٹا',/atta|flour|wheat|آٹا|گندم/i],
  ['rice','Rice','چاول',/rice|چاول/i],
  ['daal','Daal','دالیں',/daal|dal|pulse|lentil|دال/i],
  ['spices','Spices','مصالحے',/spice|masala|مصالح|مرچ/i],
  ['oil','Oil & Ghee','تیل اور گھی',/oil|ghee|تیل|گھی/i],
  ['nuts','Dry Fruits','خشک میوہ جات',/nut|dry fruit|میوہ|بادام/i],
  ['grocery','Grocery','کریانہ',/grocery|کریانہ/i],
  ['other','Other','دیگر سامان',null],
];
export function categoryFor(product){return categories.find(([, , ,pattern])=>pattern?.test(product.category||''))?.[0]||'other';}
// Spices, dry fruits, tea and methi are sold in small packs, so people see and type grams. Stock and bills stay in kg underneath.
export const soldInGrams=product=>product?.product_type==='WEIGHT_OR_VOLUME'&&product.unit==='kg'&&
  (['spices','nuts'].includes(categoryFor(product))||/\btea\b|چائے/i.test(product.category||'')||/methi/i.test(product.name||''));
export const smallPacks=[['0.025','25 g'],['0.05','50 g'],['0.1','100 g'],['0.25','250 g'],['0.5','500 g'],['1','1 kg']];
// Paisa arithmetic, because 0.1 is not exact in floating point.
export const per100g=kgPrice=>Math.round(Number(kgPrice)*10)/100;
export const perKg=price=>{const text=String(price).trim();return /^\d+(\.\d{1,2})?$/.test(text)?(Math.round(Number(text)*100)/10).toFixed(2):text;};
export function gramsFrom(kg){return String(kg).trim()===''?'':String(Math.round(Number(kg)*1000));}
export function kgFrom(grams){
  const digits=String(grams).replace(/\D/g,'').slice(0,6);
  return digits===''?'':String(Number(digits)/1000);
}
export function stepGrams(kg,step){return kgFrom(Math.max(0,Number(gramsFrom(kg)||0)+step));}
export function weightText(kg){return Math.abs(Number(kg))<1?`${gramsFrom(kg)} g`:`${Number(kg)} kg`;}
export function stepQuantity(value,step){
  const match=/^(\d{1,9})(?:\.(\d{0,3}))?$/.exec(String(value).trim());
  const scaled=match?Number(match[1])*1000+Number((match[2]||'').padEnd(3,'0')):0;
  const [whole,decimal]=(Math.max(0,scaled+step*1000)/1000).toFixed(3).split('.');
  const fraction=decimal.replace(/0+$/,'');
  return fraction?`${whole}.${fraction}`:whole;
}
