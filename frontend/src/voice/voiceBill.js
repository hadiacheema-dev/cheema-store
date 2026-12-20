// Hands a spoken item to the New Sale screen. It can only put a line on the open bill; a person still finishes the sale.
let receiver=null, waiting=null;
export function sendToBill(item){
  if(receiver)return receiver(item);
  waiting=item;return null;
}
export function onSpokenItem(handler){
  receiver=handler;
  if(waiting){const item=waiting;waiting=null;handler(item);}
  return()=>{if(receiver===handler)receiver=null;};
}
export const forgetSpokenItem=()=>{waiting=null;};
