// Understands short spoken requests. It knows only everyday staff work: no cost, profit, salaries, price changes or payments.
import {soldInGrams} from '../pages/posTerminalModel.js';

const numbers={ek:1,one:1,a:1,do:2,two:2,teen:3,three:3,char:4,chaar:4,four:4,paanch:5,panch:5,five:5,six:6,chay:6,seven:7,saat:7,eight:8,aath:8,nine:9,nau:9,ten:10,das:10,
  twenty:20,bees:20,fifty:50,pachas:50,half:.5,aadha:.5,adha:.5,pao:.25,quarter:.25,dedh:1.5,dhai:2.5,
  'ایک':1,'دو':2,'تین':3,'چار':4,'پانچ':5,'چھ':6,'چھے':6,'سات':7,'آٹھ':8,'نو':9,'دس':10,'بیس':20,'پچیس':25,'پچاس':50,'آدھا':.5,'آدھی':.5,'پاو':.25,'ڈیڑھ':1.5,'ڈھائی':2.5};
const hundreds=new Set(['hundred','sau','so','سو']);
const units={g:'g',gm:'g',gram:'g',grams:'g','گرام':'g',kg:'kg',kgs:'kg',kilo:'kg',kilos:'kg',kilogram:'kg',kilograms:'kg','کلو':'kg',
  litre:'litre',litres:'litre',liter:'litre',liters:'litre','لیٹر':'litre',packet:'packet',packets:'packet','پیکٹ':'packet',bottle:'bottle',bottles:'bottle','بوتل':'bottle',piece:'piece',pieces:'piece'};
const sameWord={chini:'sugar',cheeni:'sugar',namak:'salt',chawal:'rice',chaawal:'rice',aata:'atta',ata:'atta',flour:'atta',gandum:'wheat',chilli:'mirch',chili:'mirch',turmeric:'haldi',
  cumin:'zeera',jeera:'zeera',zira:'zeera',coriander:'dhania',dhaniya:'dhania',tea:'chai',patti:'patti',tel:'oil',dal:'daal',dhal:'daal',almond:'almonds',badam:'almonds',red:'lal',laal:'lal',cardamom:'elaichi',
  cinnamon:'darchini',cloves:'laung',fennel:'saunf',lentils:'daal'};

export function words(text){
  return String(text).toLowerCase().normalize('NFKC').replace(/[\u064B-\u0652\u0670]/g,'').replace(/[يى]/g,'ی').replace(/ك/g,'ک').replace(/ؤ/g,'و')
    .replace(/[۰-۹]/g,d=>'۰۱۲۳۴۵۶۷۸۹'.indexOf(d)).replace(/(\d)([^\d.\s])/g,'$1 $2').replace(/[^\p{L}\p{N}.\s]/gu,' ').replace(/\.(?!\d)/g,' ').split(/\s+/).filter(Boolean);
}
const has=(list,...options)=>options.some(option=>list.includes(option));

// Returns kg (or pieces) as the exact text the bill uses, e.g. "100 gram" -> "0.1".
export function spokenAmount(list){
  let value=null, unit=null, used=new Set();
  list.forEach((word,index)=>{
    if(units[word]){unit??=units[word];used.add(index);return;}
    if(unit)return;
    if(/^\d+(\.\d+)?$/.test(word)){value=(value??0)+Number(word);used.add(index);}
    else if(hundreds.has(word)&&value!==null){value*=100;used.add(index);}
    else if(numbers[word]!==undefined&&!(word==='a'||word==='do'&&!units[list[index+1]]&&!hundreds.has(list[index+1]))){value=(value??0)+numbers[word];used.add(index);}
  });
  return {value,unit,rest:list.filter((_,index)=>!used.has(index))};
}

export function findProducts(list,products){
  const spoken=new Set(list.map(word=>sameWord[word]??word));
  const scored=products.map(product=>{
    const score=[product.name,product.name_urdu].filter(Boolean).map(name=>{
      const own=words(name), hit=own.filter(word=>word.length>1&&spoken.has(word)).length;
      return hit?hit*10+hit/own.length:0;
    });
    return {product,score:Math.max(0,...score)};
  }).filter(item=>item.score>0).sort((a,b)=>b.score-a.score);
  const best=scored[0]?.score;
  const top=scored.filter(item=>item.score===best).map(item=>item.product);
  // "mirch" fits many spices equally well, so let the person choose.
  return (top.length>1?top:best%10===1%10||best>=11?top:scored.filter(item=>item.score>=10&&item.score>best-1).map(item=>item.product)).slice(0,6);
}

// The quantity to put on the bill, or null when the unit does not suit the item.
export function billQuantity(product,value,unit){
  if(value===null||!(value>0))return null;
  if(product.product_type==='SERVICE')return null;
  if(product.product_type==='PACKAGED')return Number.isInteger(value)&&!['g','kg','litre'].includes(unit)?String(value):null;
  if(product.unit==='kg'){
    const grams=Math.round(unit==='g'?value:unit==='kg'?value*1000:unit?NaN:soldInGrams(product)&&value>=10?value:value*1000);
    return grams>0&&grams<=1000000?String(grams/1000):null;
  }
  return !unit||unit===product.unit?String(Math.round(value*1000)/1000):null;
}

const pages=[['/receipts','Receipts',['receipt','receipts','raseed','rasid','رسید','رسیدیں']],['/customers','Udhaar',['udhaar','udhar','credit','ادھار']],
  ['/chakki','Atta Chakki',['grinding','chakki','pisai','پسائی','چکی']],['/items','Items',['items','list','سامان']],['/sales','New Sale',['sale','sales','counter','فروخت','سیل']]];
const pageFor=list=>pages.find(([, ,keys])=>has(list,...keys));

export function understand(text,products){
  const list=words(text);
  if(!list.length)return {kind:'unknown'};
  if(has(list,'profit','munafa','munafah','منافع','salary','salaries','tankhwa','tankhwah','تنخواہ','cost','laagat','لاگت','report','reports','رپورٹ','رپورٹیں','expenses','اخراجات','password','پاسورڈ'))return {kind:'owner-only'};
  if(has(list,'owner','malik','maalik','مالک','problem','issue','masla','maslah','مسئلہ','kharab','خراب','broken')||/not working|کام نہیں|nahi chal/.test(list.join(' ')))return {kind:'tell-owner',message:String(text).trim().slice(0,300)};
  const asksPrice=has(list,'price','rate','qeemat','keemat','قیمت','ریٹ');
  if(asksPrice&&has(list,'change','badlo','badal','increase','reduce','بدلو','بدل','بدلیں','بڑھا','بڑھاو','کم'))return {kind:'tell-owner',message:String(text).trim().slice(0,300),priceChange:true};
  if(has(list,'how','kaise','kese','tarika','کیسے','طریقہ')&&!has(list,'much','many')){
    const topic=has(list,'udhaar','udhar','credit','ادھار')?'udhaar':has(list,'jazzcash','easypaisa','online','جاز','ایزی')?'online':
      has(list,'receipt','print','reprint','raseed','رسید')?'receipt':has(list,'gram','grams','spice','spices','masala','گرام','مصالحہ')?'grams':'sale';
    return {kind:'help',topic};
  }
  const {value,unit,rest}=spokenAmount(list);
  const found=findProducts(rest,products);
  const page=pageFor(list);
  if(page&&(has(list,'open','show','go','kholo','dikhao','کھولو','کھولیں','دکھاو','دکھائیں','print','reprint','چھاپو')||!found.length))return {kind:'open',path:page[0],label:page[1]};
  if(!found.length)return {kind:'unknown'};
  if(asksPrice||has(list,'kitne','kitnay','کتنے')||/how much (is|for)/.test(list.join(' ')))return {kind:'price',products:found};
  if(has(list,'stock','left','available','mojood','bacha','baqi','موجود','بچا','باقی','اسٹاک'))return {kind:'stock',products:found};
  if(value!==null||has(list,'add','sell','bill','daalo','dalo','ڈالو','ڈالیں','شامل','بیچو'))return {kind:'add',products:found,value,unit};
  return {kind:'price',products:found};
}
