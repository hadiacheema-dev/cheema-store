import {words} from './words.js';
import {extraWords} from './words-extra.js';
import {advancedWords} from './words-advanced.js';
import {simpleWords} from './words-simple.js';
const dictionary={...words,...extraWords,...advancedWords,...simpleWords};
const keyOf=value=>value.trim().replaceAll('_',' ').replace(/\s+/g,' ').toLocaleLowerCase();
const normalized=new Map(Object.entries(dictionary).map(([key,value])=>[keyOf(key),value]));
export function translate(value,language){
  if(language!=='ur'||typeof value!=='string')return value;
  const key=value.trim();
  const simple=key.replace(/\s+[·/]\s+[\u0600-\u06ff?].*$/,'').trim();
  const exact=normalized.get(keyOf(key))||normalized.get(keyOf(simple));
  if(exact)return value.match(/^\s*/)[0]+exact+value.match(/\s*$/)[0];
  const stock=key.match(/^There is not enough (.+) in stock\.$/);
  if(stock)return stock[1]+' کا اسٹاک کافی نہیں۔ مقدار کم کریں۔';
  const price=key.match(/^Review the current price for (.+) before confirming\.$/);
  if(price)return 'بل مکمل کرنے سے پہلے '+price[1]+' کی نئی قیمت دیکھیں۔';
  const prefix=key.match(/^([/·]\s*)(.+)$/);
  if(prefix){const text=translate(prefix[2],language);if(text!==prefix[2])return ' '+prefix[1]+text+' ';}
  if(simple!==key&&/[\u0600-\u06ff]/.test(key))return key.slice(key.search(/[\u0600-\u06ff]/));
  const bracket=key.match(/^(.+?)\s*\((PKR|kg|PKR \/ .+)\)$/i);
  if(bracket){const text=translate(bracket[1],language);if(text!==bracket[1])return text+' ('+translate(bracket[2],language)+')';}
  return value;
}
