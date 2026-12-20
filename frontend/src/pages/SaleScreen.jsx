import {useEffect,useState} from 'react';
import {Minus,Plus,ScanLine,Search,Trash2} from 'lucide-react';
import {T,useLanguage} from '../ui/Language';
import BarcodeInput from '../components/BarcodeInput';
import {rs} from './simpleFormat';
import {categories,categoryFor,gramsFrom,kgFrom,per100g,smallPacks,soldInGrams,stepGrams,stepQuantity} from './posTerminalModel';
import './SaleScreen.css';

const weights=[['0.25','¼'],['0.5','½'],['1','1'],['2','2'],['5','5'],['10','10']];
// Small goods show the price of 100 g, everything else the price of one kg, litre or piece.
const unitPrice=(product,price)=>soldInGrams(product)?[rs(per100g(price)),'100 g']:[rs(price),product.unit];
const mostShown=48;
const readCounts=key=>{try{const saved=JSON.parse(localStorage.getItem(key)||'{}');return saved&&typeof saved==='object'?saved:{};}catch{return {};}};

export default function SaleScreen({branch,barcodeRef,scan,hardwareSettings,loaded,products,term,setTerm,add,cart,update,remove,clearBill,
  confirmedQuote,error,notice,setError,payment,scanning,busy}){
  const {t,language}=useLanguage();
  const main=product=>language==='ur'&&product.name_urdu||product.name;
  const second=product=>language==='ur'?product.name_urdu&&product.name:product.name_urdu;
  const [category,setCategory]=useState('all');
  // Items sold most on this computer come first. The order is read once, so nothing moves under a finger.
  const countKey=`cheema-often-sold:${branch}`;
  const [counts]=useState(()=>readCounts(countKey));
  const search=term.trim().toLocaleLowerCase();
  const used=categories.filter(([key])=>products.some(product=>categoryFor(product)===key));
  const matching=products.filter(p=>(!search||[p.name,p.name_urdu,p.barcode].some(v=>v?.toLocaleLowerCase().includes(search)))&&
    (search||category==='all'||categoryFor(p)===category)).sort((a,b)=>(counts[b.id]||0)-(counts[a.id]||0));
  function choose(product){
    const latest=readCounts(countKey);
    try{localStorage.setItem(countKey,JSON.stringify({...latest,[product.id]:(latest[product.id]||0)+1}));}catch{/* The list simply keeps its usual order. */}
    setTerm('');
    add(product);
  }
  // One box for everything: a scanned code, a typed code, or part of a name.
  function enter(value){
    if(/^CS-\d+-\d+$/.test(value)||products.some(p=>p.barcode===value)){setTerm('');scan(value);}
    else if(matching.length===1)choose(matching[0]);
    else if(/^\d{6,}$/.test(value)){setTerm('');scan(value);}
    else if(!matching.length)setError('No matching items.');
  }
  const lastProductId=cart.at(-1)?.product.id;
  useEffect(()=>{
    const input=document.getElementById(`pos-quantity-${lastProductId}`);
    const active=document.activeElement;
    const editing=active!==input&&active?.closest('.sale-payment')&&['INPUT','SELECT'].includes(active.tagName);
    if(input&&input.value===''&&!editing)input.focus();
  },[lastProductId]);
  return <div className="sale-grid">
    <section className="sale-find">
      <label className="simple-search"><Search/><BarcodeInput ref={barcodeRef} value={term} aria-label={t('Scan barcode or type a name')} placeholder={t('Scan barcode or type a name')}
        onChange={event=>setTerm(event.target.value)} onScan={enter} acceptTab={hardwareSettings.scannerTerminator==='tab'}/></label>
      {(error||notice||scanning>0)&&<p className={error?'error':'simple-ok'} role={error?'alert':'status'}><T>{error||notice||'Looking up barcode…'}</T></p>}
      {used.length>1&&!search&&<div className="chips" role="group" aria-label="Product categories">
        <button type="button" aria-pressed={category==='all'} onClick={()=>setCategory('all')}><T>All items</T></button>
        {used.map(([key,en,ur])=><button type="button" key={key} aria-pressed={category===key} onClick={()=>setCategory(key)}>{t('Cash')==='Cash'?en:ur}</button>)}</div>}
      {!loaded&&!error&&<p role="status"><T>Loading…</T></p>}
      <div className="sale-items">{matching.slice(0,mostShown).map(product=><button type="button" key={product.id} disabled={busy} onClick={()=>choose(product)}>
        <strong>{main(product)}</strong>{second(product)&&<small>{second(product)}</small>}
        <b>{unitPrice(product,product.selling_price)[0]}<small> / <T>{unitPrice(product,product.selling_price)[1]}</T></small></b></button>)}</div>
      {loaded&&!matching.length&&<p><T>No matching items.</T></p>}
      {matching.length>mostShown&&<p className="sale-more"><T>Type a name to find more items.</T></p>}
    </section>
    <section className="sale-bill" aria-label="Bill">
      <header><h1><T>Bill</T></h1>{cart.length>0&&<button type="button" disabled={busy||scanning>0} onClick={clearBill}><Trash2 size={18}/><T>Clear</T></button>}</header>
      {!cart.length&&<div className="sale-empty"><ScanLine size={44}/><p><T>Scan or tap an item to start.</T></p></div>}
      <ul className="sale-lines">{cart.map(row=>{
        const {product}=row, loose=product.product_type!=='PACKAGED', grams=soldInGrams(product), [shownPrice,shownUnit]=unitPrice(product,row.price);
        const step=by=>update(product.id,'quantity',grams?stepGrams(row.quantity,by*50):stepQuantity(row.quantity,by));
        return <li key={product.id}>
          <div className="sale-line-name"><strong>{main(product)}</strong><small>{shownPrice} / <T>{shownUnit}</T></small></div>
          <b className="sale-line-total">{confirmedQuote?rs(confirmedQuote.items.find(item=>item.product_id===product.id)?.line_total):'—'}</b>
          <div className="sale-quantity">
            <button type="button" aria-label={`Decrease ${product.name}`} disabled={Number(row.quantity)<=(grams?0.05:1)} onClick={()=>step(-1)}><Minus size={20}/></button>
            <input id={`pos-quantity-${product.id}`} aria-label={`Quantity for ${product.name}`} inputMode={loose&&!grams?'decimal':'numeric'} autoComplete="off" value={grams?gramsFrom(row.quantity):row.quantity}
              onFocus={event=>event.target.select()} onChange={event=>update(product.id,'quantity',grams?kgFrom(event.target.value):event.target.value)} onKeyDown={event=>{if(event.key==='Enter')barcodeRef.current?.focus();}}/>
            <button type="button" aria-label={`Increase ${product.name}`} onClick={()=>step(1)}><Plus size={20}/></button>
            <span><T>{grams?'g':product.unit}</T></span>
            <button type="button" className="sale-remove" aria-label={`Remove ${product.name}`} onClick={()=>remove(product.id)}><Trash2 size={20}/></button>
          </div>
          {loose&&(product.id===lastProductId||!row.quantity)&&<div className="sale-weights" role="group" aria-label={`Quick weight for ${product.name}`}>{(grams?smallPacks:weights).map(([value,label])=>
            <button type="button" key={value} aria-pressed={row.quantity===value} onClick={()=>update(product.id,'quantity',value)}><T>{label}</T>{grams&&<small>{rs(Math.round(Number(row.price)*Number(value)*100)/100)}</small>}</button>)}</div>}
        </li>;})}</ul>
      {cart.length>0&&<>
        <div className="sale-total"><span><T>Total</T></span><strong>{confirmedQuote?rs(confirmedQuote.total):'…'}</strong></div>
        {payment}
      </>}
    </section>
  </div>;
}
