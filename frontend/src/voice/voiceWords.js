import {per100g,soldInGrams,weightText} from '../pages/posTerminalModel.js';
import {rs} from '../pages/simpleFormat.js';

const unitWords={kg:'کلو',litre:'لیٹر',packet:'پیکٹ',bottle:'بوتل',piece:'عدد',bag:'تھیلا'};
const grams=text=>text.replace(' g',' گرام').replace(' kg',' کلو');
export const itemName=(product,ur)=>ur?product.name_urdu||product.name:product.name;
export function amountText(product,quantity,ur){
  if(product.unit==='kg')return ur?grams(weightText(quantity)):weightText(quantity);
  return `${Number(quantity)} ${ur?unitWords[product.unit]||product.unit:product.unit}`;
}
export function priceText(product,ur){
  const small=soldInGrams(product), price=rs(small?per100g(product.selling_price):product.selling_price);
  return `${itemName(product,ur)}: ${ur?price.replace('Rs ','')+' روپے':price} / ${small?ur?'100 گرام':'100 g':ur?unitWords[product.unit]||product.unit:product.unit}`;
}
export function stockText(product,ur){
  if(product.product_type==='SERVICE')return priceText(product,ur);
  const left=Number(product.stock_quantity);
  return `${itemName(product,ur)}: `+(left>0?ur?`${amountText(product,left,ur)} باقی ہے`:`${amountText(product,left,ur)} left`:ur?'ختم ہو گیا':'out of stock');
}
const lines={
  unknown:["I did not understand. Try \"100 gram haldi\" or \"price of sugar\".","سمجھ نہیں آیا۔ کہیں: \"سو گرام ہلدی\" یا \"چینی کی قیمت\"۔"],
  'owner-only':["Only the owner can see or change that, on their own screens. I can't do it by voice.","یہ صرف مالک اپنی سکرین پر دیکھ یا بدل سکتا ہے۔ میں آواز سے نہیں کر سکتا۔"],
  'tell-owner':["Send this message to the owner?","یہ پیغام مالک کو بھیجوں؟"],
  priceChange:["I can't change prices. Send this request to the owner?","میں قیمت نہیں بدل سکتا۔ یہ درخواست مالک کو بھیجوں؟"],
  sent:["Sent to the owner.","مالک کو بھیج دیا گیا۔"],
  choose:["Which one?","کون سی چیز؟"],
  needAmount:["Say the amount too, for example \"2 kilo sugar\" or \"100 gram haldi\".","مقدار بھی بتائیں، جیسے \"دو کلو چینی\" یا \"سو گرام ہلدی\"۔"],
  needCount:["Say how many, for example \"2 packets\".","تعداد بتائیں، جیسے \"دو پیکٹ\"۔"],
  noSale:["Your account cannot make sales.","آپ کا اکاؤنٹ فروخت نہیں کر سکتا۔"],
  service:["Use Atta Chakki for grinding orders.","پسائی کے لیے آٹا چکی کا صفحہ استعمال کریں۔"],
  noPage:["Your account cannot open that page.","آپ کا اکاؤنٹ یہ صفحہ نہیں کھول سکتا۔"],
  busyBill:["Finish the waiting bill first.","پہلے رکا ہوا بل مکمل کریں۔"],
  'help-sale':["Open New Sale, tap the items, set the amount, choose how they paid, then press Finish sale.","نئی فروخت کھولیں، چیز دبائیں، مقدار لکھیں، ادائیگی چنیں، پھر فروخت مکمل کریں دبائیں۔"],
  'help-grams':["Tap the spice, then press a pack like 100 g, or type the grams.","مصالحہ دبائیں، پھر 100 گرام جیسا پیکٹ دبائیں یا گرام لکھیں۔"],
  'help-udhaar':["Add the items, choose Udhaar, pick the customer, then save the bill.","چیزیں شامل کریں، ادھار چنیں، گاہک چنیں، پھر بل محفوظ کریں۔"],
  'help-online':["Choose JazzCash, EasyPaisa or Bank, then type the payment number. Hand over the goods after the payment is checked.","جاز کیش، ایزی پیسہ یا بینک چنیں، پھر ادائیگی کا نمبر لکھیں۔ ادائیگی چیک ہونے کے بعد سامان دیں۔"],
  'help-receipt':["Open Receipts, find the bill, then press print again.","رسیدیں کھولیں، بل تلاش کریں، پھر دوبارہ پرنٹ کریں۔"],
  'no-speech':["I did not hear anything. Press the microphone and speak.","آواز نہیں آئی۔ مائیک دبائیں اور بولیں۔"],
  blocked:["The microphone is blocked. Allow it in the browser, or type below.","مائیک بند ہے۔ براؤزر میں اجازت دیں یا نیچے لکھیں۔"],
  offline:["Speech is not available right now. You can type below.","ابھی آواز کام نہیں کر رہی۔ نیچے لکھ سکتے ہیں۔"],
};
export const line=(key,ur)=>lines[key][ur?1:0];
export const addedText=(product,quantity,ur)=>ur?`${itemName(product,ur)}، ${amountText(product,quantity,ur)} بل میں شامل۔ بل دیکھ لیں۔`:`Added ${amountText(product,quantity,ur)} ${itemName(product,ur)}. Please check the bill.`;
export const openedText=(label,ur)=>ur?`${label} کھول دیا۔`:`Opened ${label}.`;
