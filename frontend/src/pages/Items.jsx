import {useEffect,useState} from "react";
import {Link,useLocation,useOutletContext,useSearchParams} from "react-router-dom";
import {Plus,Search} from "lucide-react";
import api from "../services/api";
import {T,useLanguage} from "../ui/Language";
import {formatQuantity,stockStatus} from "./inventoryPresentation";
import InventoryProductForm from "./InventoryProductForm";
import InventoryStockDialog from "./InventoryStockDialog";
import {per100g,soldInGrams,weightText} from "./posTerminalModel";
import ItemSheet from "./ItemSheet";
import {failureText,rs} from "./simpleFormat";
import "./Inventory.css";

const pageSize=60;
export default function Items(){
  const employee=useOutletContext(), location=useLocation();
  const {t,language}=useLanguage();
  const main=product=>language==='ur'&&product.name_urdu||product.name;
  const second=product=>language==='ur'?product.name_urdu&&product.name:product.name_urdu;
  const [params,setParams]=useSearchParams();
  const low=params.get("show")==="low";
  const [products,setProducts]=useState(null), [revision,setRevision]=useState(0);
  const [error,setError]=useState(""), [notice,setNotice]=useState("");
  const [term,setTerm]=useState(""), [shown,setShown]=useState(pageSize);
  const [open,setOpen]=useState(null);
  const can=permission=>employee.permissions.includes(permission);
  useEffect(()=>{
    const controller=new AbortController();
    api.get("/products",{signal:controller.signal,timeout:15000}).then(({data})=>{if(!controller.signal.aborted){setProducts(data);setError("");}})
      .catch(failure=>{if(!controller.signal.aborted)setError(failureText(failure));});
    return()=>controller.abort();
  },[revision]);
  const search=term.trim().toLocaleLowerCase();
  const matching=(products??[]).filter(product=>(!low||["low","out"].includes(stockStatus(product)))&&
    (!search||[product.name,product.name_urdu,product.barcode].some(text=>text?.toLocaleLowerCase().includes(search))))
    .sort((a,b)=>a.name.localeCompare(b.name));
  const done=message=>{setOpen(null);setNotice(message);setRevision(value=>value+1);};
  const selected=open?.product;
  return <section className="simple-page">
    <header className="simple-heading"><h1><T>Items</T></h1>
      {can("inventory")&&can("prices")&&<button type="button" className="main-button" onClick={()=>setOpen({mode:"new"})}><Plus/><T>Add item</T></button>}</header>
    {location.state?.hint&&!notice&&<p className="simple-hint"><T>{location.state.hint}</T></p>}
    {notice&&<p className="simple-ok" role="status"><T>{notice}</T></p>}
    {error&&<p className="error" role="alert"><T>{error}</T></p>}
    <label className="simple-search"><Search/><input type="search" value={term} placeholder={t("Search by name or code")} aria-label={t("Search by name or code")}
      onChange={event=>{setTerm(event.target.value);setShown(pageSize);}}/></label>
    <div className="chips" role="group" aria-label="Stock filter">
      <button type="button" aria-pressed={!low} onClick={()=>setParams({})}><T>All items</T></button>
      <button type="button" aria-pressed={low} onClick={()=>setParams({show:"low"})}><T>Running low</T></button></div>
    {!products&&!error&&<p role="status"><T>Loading…</T></p>}
    {products&&<ul className="simple-list item-list">{matching.slice(0,shown).map(product=>{
      const status=stockStatus(product);
      return <li key={product.id}><button type="button" onClick={()=>{setNotice("");setOpen({mode:"sheet",product});}}>
        <span><b>{main(product)}</b>{second(product)&&<small>{second(product)}</small>}
          {(status==="low"||status==="out")&&<mark><T>{status==="low"?"Low stock":"Out of stock"}</T></mark>}</span>
        <span className="item-price">{soldInGrams(product)?<b>{rs(per100g(product.selling_price))}<small> / <T>100 g</T></small></b>:<b>{rs(product.selling_price)}<small> / <T>{product.unit}</T></small></b>}
          {status!=="service"&&<small>{soldInGrams(product)&&Number(product.stock_quantity)<1?weightText(product.stock_quantity):<>{formatQuantity(product.stock_quantity)} <T>{product.unit}</T></>}</small>}</span>
      </button></li>;})}</ul>}
    {products&&!matching.length&&<p><T>No matching items.</T></p>}
    {matching.length>shown&&<button type="button" className="simple-more" onClick={()=>setShown(shown+pageSize)}><T>Show more</T> ({matching.length-shown})</button>}
    {can("archive")&&<Link className="simple-more" to="/inventory"><T>Remove or restore items</T></Link>}
    {open?.mode==="sheet"&&<ItemSheet key={selected.id} product={selected} can={can} onClose={()=>setOpen(null)} onDone={done} onOpen={mode=>setOpen({mode,product:selected})}/>}
    {(open?.mode==="edit"||open?.mode==="new")&&products&&<InventoryProductForm product={selected} categories={[...new Set(products.map(product=>product.category))]}
      onClose={()=>setOpen(null)} onSaved={()=>done("Item saved.")}/>}
    {open?.mode==="history"&&<InventoryStockDialog mode="history" product={selected} onClose={()=>setOpen(null)} onChanged={()=>setRevision(value=>value+1)}/>}
  </section>;
}
