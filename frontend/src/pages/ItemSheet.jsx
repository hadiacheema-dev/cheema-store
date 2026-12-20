import {per100g,perKg,smallPacks,soldInGrams} from './posTerminalModel';
import {useEffect,useRef,useState} from "react";
import {Link} from "react-router-dom";
import {X} from "lucide-react";
import api from "../services/api";
import {T} from "../ui/Language";
import {availableStock} from "./inventoryPresentation";
import {failureText,fromThousandths,rs,shopDay,thousandths} from "./simpleFormat";

const config={timeout:15000};
// Keeps one operation id for the same entry, so pressing Save again after a lost
// connection can never record it twice.
function useSaver(done){
  const ids=useRef(new Map()), lock=useRef(false);
  const [busy,setBusy]=useState(false), [error,setError]=useState("");
  const send=async(url,body)=>{
    const signature=JSON.stringify([url,body]);
    if(!ids.current.has(signature))ids.current.set(signature,crypto.randomUUID());
    return (await api.post(url,{...body,operation_id:ids.current.get(signature)},config)).data;
  };
  const save=async(event,work)=>{
    event.preventDefault();
    if(lock.current)return;
    lock.current=true;setBusy(true);setError("");
    try{done(await work());}
    catch(failure){setError(failure.plain||failureText(failure));}
    finally{lock.current=false;setBusy(false);}
  };
  return {busy,error,send,save};
}
const stop=message=>{throw {plain:message};};

function Field({label,unit,...props}){
  return <label className="simple-field"><span><T>{label}</T>{unit&&<> (<T>{unit}</T>)</>}</span><input {...props} inputMode="decimal" autoComplete="off" required/></label>;
}
function Actions({busy,label,onBack}){
  return <div className="sheet-actions"><button type="button" onClick={onBack}><T>Back</T></button>
    <button className="main" disabled={busy}><T>{label}</T></button></div>;
}
function Problem({text}){return text?<p className="error" role="alert"><T>{text}</T></p>:null;}

function ChangePrice({product,onBack,onDone}){
  const service=product.product_type==="SERVICE";
  // Small goods are priced per 100 g here and saved per kg.
  const small=soldInGrams(product), shown=value=>small?String(per100g(value)):value, saved=(value,before)=>!small?String(value).trim():Number(value)===Number(shown(before))?before:perKg(value);
  const [sale,setSale]=useState(shown(product.selling_price)), [cost,setCost]=useState(service?product.purchase_price:shown(product.purchase_price));
  const unit=small?"Rs / 100 g":`Rs / ${product.unit}`;
  const {busy,error,send,save}=useSaver(onDone);
  return <form onSubmit={event=>save(event,async()=>{
    if(Number(sale)===Number(shown(product.selling_price))&&(service||Number(cost)===Number(shown(product.purchase_price))))stop("The price is still the same.");
    await send("/pricing/updates",{reason:"Price changed by owner",changes:[{product_id:product.id,
      previous_purchase_price:product.purchase_price,previous_selling_price:product.selling_price,
      ...(!service&&{purchase_price:saved(cost,product.purchase_price)}),selling_price:saved(sale,product.selling_price)}]});
    return "Price changed.";
  })}>
    <Problem text={error}/>
    <Field label="Selling price" unit={unit} value={sale} onChange={event=>setSale(event.target.value)} autoFocus/>
    {!service&&<Field label="Cost price" unit={unit} value={cost} onChange={event=>setCost(event.target.value)}/>}
    {!service&&Number(sale)>0&&<p className="sheet-note"><T>Profit on each</T> <b>{rs(Math.round((Number(sale)-Number(cost))*100)/100)}</b></p>}
    <Actions busy={busy} label="Save price" onBack={onBack}/>
  </form>;
}

// Bought stock is recorded as a real purchase (draft, then goods receipt). Raising the
// stock count directly would book the value of the goods as profit.
function AddStock({product,onBack,onDone}){
  const [options,setOptions]=useState(null), [loadError,setLoadError]=useState("");
  const [form,setForm]=useState({quantity:"",cost:product.purchase_price,supplier:"",paid:"CASH"});
  const attempt=useRef(null);
  const {busy,error,send,save}=useSaver(onDone);
  useEffect(()=>{
    const controller=new AbortController(), request={...config,signal:controller.signal};
    Promise.all([api.get("/suppliers",request),api.get("/purchases/funds-accounts",request)]).then(([suppliers,accounts])=>{
      if(controller.signal.aborted)return;
      const active=suppliers.data.filter(row=>row.active), cash=accounts.data.find(row=>row.method==="CASH");
      setOptions({suppliers:active,cash});
      setForm(current=>({...current,supplier:active.length===1?String(active[0].id):"",paid:cash?"CASH":"LATER"}));
    }).catch(failure=>{if(!controller.signal.aborted)setLoadError(failureText(failure));});
    return()=>controller.abort();
  },[]);
  const set=key=>event=>setForm({...form,[key]:event.target.value});
  const total=Math.round(Number(form.quantity)*Number(form.cost)*100)/100;
  async function work(){
    const quantity=form.quantity.trim();
    if(!thousandths(quantity))stop("Enter how much you bought.");
    const purchase={supplier_id:Number(form.supplier),purchase_date:shopDay(),discount:"0",freight:"0",notes:"",
      lines:[{product_id:product.id,quantity,unit:product.unit,unit_cost:String(form.cost).trim()}]};
    const signature=JSON.stringify(purchase);
    if(attempt.current?.signature!==signature)attempt.current={signature,invoice:`QUICK-${shopDay()}-${crypto.randomUUID().slice(0,8)}`};
    const body={...purchase,invoice:attempt.current.invoice};
    if(!attempt.current.draft){
      const quote=await send("/purchases/quote",body), draft=await send("/purchases/drafts",body);
      attempt.current={...attempt.current,draft:draft.id,total:quote.total};
    }
    await send(`/purchases/drafts/${attempt.current.draft}/receive`,{lines:null,
      payment:form.paid==="CASH"?{method:"CASH",account_id:options.cash.id,amount:attempt.current.total,reference:""}:null});
    return "Stock added.";
  }
  return <form onSubmit={event=>save(event,work)}>
    <Problem text={error||loadError}/>
    <Field label="How much did you buy?" unit={product.unit} value={form.quantity} onChange={set("quantity")} autoFocus/>
    <Field label="Cost of one" unit={`Rs / ${product.unit}`} value={form.cost} onChange={set("cost")}/>
    <label className="simple-field"><span><T>Bought from</T></span><select value={form.supplier} onChange={set("supplier")} required>
      <option value="">—</option>{options?.suppliers.map(row=><option key={row.id} value={row.id}>{row.name}</option>)}</select></label>
    {options&&!options.suppliers.length&&<p><Link to="/suppliers"><T>Add a supplier first</T></Link></p>}
    <div className="chips" role="group" aria-label="Payment">
      {options?.cash&&<button type="button" aria-pressed={form.paid==="CASH"} onClick={()=>setForm({...form,paid:"CASH"})}><T>Paid in cash</T></button>}
      <button type="button" aria-pressed={form.paid==="LATER"} onClick={()=>setForm({...form,paid:"LATER"})}><T>Pay later</T></button></div>
    {total>0&&<p className="sheet-note"><T>Total</T> <b>{rs(total)}</b></p>}
    <Actions busy={busy||!options} label="Add stock" onBack={onBack}/>
  </form>;
}

function CorrectCount({product,onBack,onDone}){
  const [count,setCount]=useState("");
  const {busy,error,send,save}=useSaver(onDone);
  return <form onSubmit={event=>save(event,async()=>{
    const counted=thousandths(count), recorded=thousandths(product.stock_quantity);
    if(counted===null)stop("Enter the amount you counted.");
    if(counted===recorded)stop("The count is already correct.");
    await send(`/products/${product.id}/stock-adjustments`,{direction:counted>recorded?"increase":"decrease",
      quantity:fromThousandths(Math.abs(counted-recorded)),unit:product.unit,expected_stock:product.stock_quantity,reason:"Stock count correction"});
    return "Stock count corrected.";
  })}>
    <Problem text={error}/>
    <p className="sheet-note"><T>The system says</T> <b>{availableStock(product)}</b></p>
    <Field label="How much is really in the shop?" unit={product.unit} value={count} onChange={event=>setCount(event.target.value)} autoFocus/>
    <p><small><T>Use this only to fix a wrong count. For goods you bought, use Add stock.</T></small></p>
    <Actions busy={busy} label="Save count" onBack={onBack}/>
  </form>;
}

export default function ItemSheet({product,can,onClose,onDone,onOpen}){
  const dialog=useRef(null);
  const [task,setTask]=useState(null);
  useEffect(()=>{const node=dialog.current;node.showModal();return()=>node.close();},[]);
  const goods=product.product_type!=="SERVICE";
  const Task={price:ChangePrice,stock:AddStock,count:CorrectCount}[task];
  const buying=["purchase_entry","goods_receipt","supplier_payments"].every(can)&&product.purchase_price!=null;
  return <dialog ref={dialog} className="item-sheet" aria-label={product.name} onCancel={event=>{event.preventDefault();onClose();}}>
    <header><div><h2>{product.name}</h2>{product.name_urdu&&<span lang="ur" dir="rtl">{product.name_urdu}</span>}</div>
      <button type="button" onClick={onClose} aria-label="Close"><X/></button></header>
    {Task?<Task product={product} onBack={()=>setTask(null)} onDone={onDone}/>:<>
      <dl className="money-lines"><div className="strong"><dt><T>Selling price</T></dt><dd>{soldInGrams(product)?<>{rs(per100g(product.selling_price))} / <T>100 g</T></>:<>{rs(product.selling_price)} / <T>{product.unit}</T></>}</dd></div>
        {soldInGrams(product)&&<div className="pack-prices"><dt><T>Pack prices</T></dt><dd>{smallPacks.map(([kg,label])=><span key={kg}><T>{label}</T> <b>{rs(Math.round(Number(product.selling_price)*Number(kg)*100)/100)}</b></span>)}</dd></div>}
        {product.purchase_price!=null&&goods&&<div><dt><T>Cost price</T></dt><dd>{soldInGrams(product)?<>{rs(per100g(product.purchase_price))} / <T>100 g</T></>:rs(product.purchase_price)}</dd></div>}
        {goods&&<div><dt><T>In stock</T></dt><dd>{availableStock(product)}</dd></div>}
        {product.barcode&&<div><dt><T>Barcode</T></dt><dd>{product.barcode}</dd></div>}</dl>
      <div className="sheet-tasks">
        {can("prices")&&<button type="button" onClick={()=>setTask("price")}><T>Change price</T></button>}
        {goods&&buying&&<button type="button" onClick={()=>setTask("stock")}><T>Add stock</T></button>}
        {goods&&can("stock")&&<button type="button" className="quiet" onClick={()=>setTask("count")}><T>Correct the count</T></button>}
        {can("inventory")&&<button type="button" className="quiet" onClick={()=>onOpen("edit")}><T>Edit name or barcode</T></button>}
        {goods&&can("stock_history")&&<button type="button" className="quiet" onClick={()=>onOpen("history")}><T>Stock history</T></button>}
      </div></>}
  </dialog>;
}
