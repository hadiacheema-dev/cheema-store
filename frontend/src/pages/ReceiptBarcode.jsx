import {code128} from './receiptBarcode.js';
export default function ReceiptBarcode({value}) {
  const {bits}=code128(value);
  const bars=[];
  for(let x=0;x<bits.length;){
    if(bits[x]==='0'){x++;continue;}
    let end=x+1;while(bits[end]==='1')end++;
    bars.push(<rect key={x} x={x} y="0" width={end-x} height="52"/>);x=end;
  }
  return <figure className="receipt-barcode"><svg data-value={value} role="img" aria-label={`Invoice barcode ${value}`} viewBox={`0 0 ${bits.length} 52`} preserveAspectRatio="none" shapeRendering="crispEdges"><rect width={bits.length} height="52" fill="white"/><g fill="black">{bars}</g></svg><figcaption>{value}</figcaption></figure>;
}
