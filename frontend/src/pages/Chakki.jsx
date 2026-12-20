// text-localized
import {T} from "../ui/Language";
import {useEffectEvent,useEffect,useRef,useState} from "react";
import {useLocation,useOutletContext} from "react-router-dom";
import api from "../services/api";
import {business} from "../business";
import {formatPrice,formatQuantity} from "./inventoryPresentation";
import {AllocationFields,emptyAllocation,serializeAllocations} from "./PaymentFields";
import "./Purchases.css";
import "./FinancialReports.css";

const money=value=>formatPrice(Number(value??0)/100);
const weight=value=>formatQuantity(Number(value??0)/1000)+" kg";
const text=(key,label,optional=false)=>({key,label,optional});
const ids=value=>value.split(/[ ,]+/).filter(Boolean).map(Number);
const allocations=value=>value.trim()?value.trim().split(/\n/).map(line=>{
  const [journal,account,amount]=line.trim().split(/\s+/);
  return {journal_id:Number(journal),account,amount};
}):[];
const reason=text("reason","Reason or notes");
const status=value=>value.replaceAll("_"," ");

export default function Chakki(){
  const employee=useOutletContext();
  const route=useLocation();
  const startedTask=useRef(false);
  const grants=employee.permissions;
  const enter=grants.includes("chakki_entry"), review=grants.includes("chakki_review"), owner=employee.role==="OWNER", pos=grants.includes("pos");
  const creditManager=grants.includes("credit_manage");
  const [data,setData]=useState(null),[products,setProducts]=useState([]),[filters,setFilters]=useState({});
  const [form,setForm]=useState(null),[slip,setSlip]=useState(null),[payments,setPayments]=useState([emptyAllocation()]);
  const [busy,setBusy]=useState(false),[error,setError]=useState(""),[notice,setNotice]=useState("");
  const [orderView,setOrderView]=useState(route.state?.task==="collect"?"READY":"pending");
  const [charge,setCharge]=useState(null);
  const lock=useRef(false),pending=useRef(null);
  const filtered=()=>Object.fromEntries(Object.entries(filters).filter(([,value])=>value));
  async function load(){
    const [view,list]=await Promise.all([api.get("/chakki",{params:filtered()}),api.get("/products")]);
    setData(view.data);setProducts(list.data);
  }
  async function run(action){
    if(lock.current)return;
    lock.current=true;setBusy(true);setError("");setNotice("");
    try{await action();}
    catch(failure){setError(failure.response?.data?.error?.message||"Unable to complete this request. Check the local connection.");}
    finally{lock.current=false;setBusy(false);}
  }
  const initialize=useEffectEvent(()=>{if(enter||review||pos)run(load);});
  useEffect(()=>{initialize();},[enter,review,pos]);
  const name=id=>products.find(item=>item.id===id)?.name||"Product #"+id;
  const merchandise=products.filter(item=>item.unit==="kg"&&item.product_type!=="SERVICE");
  const services=products.filter(item=>item.unit==="kg"&&item.product_type==="SERVICE");
  const select=(key,label,items)=>({key,label,items});
  function open(title,path,fields,defaults={},convert=value=>value){
    setForm({title,path,fields,values:defaults,convert});setError("");
  }
  function receiveGrinding(){
    open("Receive customer grain","/chakki/orders",[
      text("customer","Customer name",true),select("product_id","Grinding service",services.map(item=>[item.id,item.name])),
      text("grain","Grain type"),text("kg","Received weight (kg)"),reason,text("phone","Contact number",true),
      {key:"expected",label:"Expected completion (Pakistan time)",type:"datetime-local",optional:true}
    ],{},value=>({...value,expected:value.expected?value.expected+"+05:00":null}));
  }
  const startGrinding=useEffectEvent(()=>receiveGrinding());
  useEffect(()=>{
    if(route.state?.task==="new"&&enter&&services.length&&!startedTask.current){
      startedTask.current=true;startGrinding();
    }
  },[data,enter,services.length,route.state?.task]);
  useEffect(()=>{
    setCharge(null);
    if(form?.path!=="/chakki/orders"||!form.values.product_id||!(Number(form.values.kg)>0))return;
    const controller=new AbortController();
    const timer=setTimeout(()=>api.get(`/products/${form.values.product_id}/price-quote`,{
      signal:controller.signal,params:{quantity:form.values.kg,unit:"kg"}
    }).then(({data})=>setCharge(data)).catch(()=>{}),200);
    return()=>{clearTimeout(timer);controller.abort();};
  },[form?.path,form?.values.product_id,form?.values.kg]);
  function quantities(products){return products.map(id=>text("p"+id,name(id)+" (kg)",true));}
  function selectedWeights(values,products){return products.filter(id=>Number(values["p"+id])>0).map(id=>({product_id:id,kg:values["p"+id]}));}
  function measure(batch,approval){
    const products=batch.specification.outputs;
    const values=Object.fromEntries((batch.measure?.outputs||[]).map(row=>["p"+row.product_id,row.kg]));
    open(approval?"Approve Batch":"Record Actual Output",`/chakki/batches/${batch.id}/${approval?"complete":"measure"}`,[
      ...quantities(products),text("normal_loss","Normal loss (kg)"),text("abnormal_loss","Abnormal loss (kg)"),
      text("exception","Explanation for unusual yield or loss",true),
      ...(approval?[{key:"costs",label:"Additional costs (journal ID, account code, PKR per line)",area:true},
        {key:"costs_complete",label:"All actual costs included",check:true}]:[]),reason
    ],{...values,normal_loss:batch.measure?.normal_loss||"0",abnormal_loss:batch.measure?.abnormal_loss||"0",exception:batch.measure?.exception||""},
    value=>({outputs:selectedWeights(value,products),normal_loss:value.normal_loss,abnormal_loss:value.abnormal_loss,
      exception:value.exception||"",costs:allocations(value.costs||""),costs_complete:!!value.costs_complete,reason:value.reason}));
  }
  async function save(event){
    event.preventDefault();
    await run(async()=>{
      const body=form.convert(form.values);
      if(form.path.endsWith("/payments"))body.payments=serializeAllocations(payments);
      const signature=JSON.stringify([form.path,body]);
      if(pending.current?.signature!==signature)pending.current={signature,id:crypto.randomUUID()};
      await api.post(form.path,{...body,operation_id:pending.current.id},{timeout:15000});
      pending.current=null;setForm(null);await load();setNotice("Record saved.");
    });
  }
  async function download(){
    const result=await api.get("/chakki",{params:{...filtered(),export:"csv"},responseType:"blob"});
    const url=URL.createObjectURL(result.data),link=document.createElement("a");
    link.href=url;link.download="chakki.csv";link.click();setTimeout(()=>URL.revokeObjectURL(url),1000);
  }
  if(!enter&&!review&&!pos)return <section className="panel"><h1><T>{"Chakki Management"}</T></h1><p><T>{"Access requires permission."}</T></p></section>;
  const batches=data?.batches||[], orders=data?.orders||[];
  const count=(key,items)=>items.reduce((total,item)=>total+(item[key]||0),0);
  return <div className="purchase-page">
    <section className="panel financial-controls">
      <h1><T>{"Chakki Production and Grinding "}</T><small lang="ur" dir="rtl">چکی کی پیداوار اور پسائی</small></h1>
      <p>{data?.branch}</p>{error&&<p role="alert"><T>{error}</T></p>}{notice&&<p role="status"><T>{notice}</T></p>}{busy&&<p role="status"><T>{"Working..."}</T></p>}
      <form onSubmit={event=>{event.preventDefault();run(load);}}><fieldset className="purchase-fields" disabled={busy}>
        {[["start","From"],["end","Through"]].map(([key,title])=><label key={key}><T>{title}</T><input type="date" value={filters[key]||""}
          onChange={e=>setFilters({...filters,[key]:e.target.value})}/></label>)}
        <label><T>{"Product"}</T><select value={filters.product||""} onChange={e=>setFilters({...filters,product:e.target.value})}>
          <option value=""><T>{"All"}</T></option>{products.map(item=><option key={item.id} value={item.id}>{item.name}</option>)}</select></label>
        <label><T>{"Recorded by employee ID"}</T><input inputMode="numeric" value={filters.employee||""} onChange={e=>setFilters({...filters,employee:e.target.value})}/></label>
        <button className="secondary-btn"><T>{"Apply Filters"}</T></button>
      </fieldset></form>
      <details className="form-advanced"><summary><T>Production tools</T></summary><div className="financial-buttons">
        {owner&&<button className="secondary-btn" disabled={busy} onClick={()=>open("New recipe","/chakki/recipes",[
          text("name","Recipe name"),text("inputs","Input product IDs"),text("outputs","Output product IDs"),
          text("byproducts","By-product IDs (optional)",true),text("minimum_yield","Minimum primary yield (%)"),
          text("maximum_yield","Maximum primary yield (%)"),text("tolerance","Normal loss review threshold (kg)"),reason
        ],{},value=>({...value,inputs:ids(value.inputs),outputs:ids(value.outputs),byproducts:ids(value.byproducts||""),
                      method:"WEIGHT"}))}><T>{"Configure Recipe"}</T></button>}
        {enter&&<button className="primary-btn" disabled={busy||!data?.recipes.length} onClick={()=>open("New production batch","/chakki/batches",[
          select("recipe_id","Recipe",data.recipes.map(item=>[item.id,item.name])),reason
        ])}><T>{"New Batch"}</T></button>}
        {review&&<button className="secondary-btn" disabled={busy} onClick={()=>run(download)}><T>{"Export CSV"}</T></button>}
        {review&&<button className="secondary-btn" onClick={()=>{setSlip(null);setTimeout(()=>window.print(),0);}}><T>{"Print Report"}</T></button>}
      </div></details>
      {enter&&<button className="primary-btn" disabled={busy} onClick={receiveGrinding}><T>Receive Grinding</T></button>}
      {owner&&<details><summary><T>{"Catalogue IDs for recipes"}</T></summary><ul>{merchandise.map(item=><li key={item.id}>{item.id} / {item.name}</li>)}</ul></details>}
      {form&&<form onSubmit={save}><fieldset className="purchase-fields" disabled={busy}><legend><T>{form.title}</T></legend>
        {form.path==="/chakki/orders"&&<p className="workflow-help"><T>{"Label the customer's bag and keep it separate from store stock."}</T></p>}
        {form.fields.map(field=>{
          const change=e=>setForm({...form,values:{...form.values,[field.key]:field.check?e.target.checked:e.target.value}});
          return <label key={field.key}><T>{field.label}</T>
            {field.items?<select required={!field.optional} value={form.values[field.key]??""} onChange={change}>
              <option value=""><T>{"Choose"}</T></option>{field.items.map(([id,label])=><option key={id} value={id}><T>{label}</T></option>)}</select>:
              field.check?<input type="checkbox" checked={!!form.values[field.key]} onChange={change}/>:
              field.area?<textarea value={form.values[field.key]??""} onChange={change}/>:
              <input type={field.type||"text"} required={!field.optional} value={form.values[field.key]??""} onChange={change}/>}
          </label>;
        })}
        {form.path==="/chakki/orders"&&charge&&<dl className="closing-summary"><div><dt><T>{"Grinding rate"}</T></dt><dd>{formatPrice(charge.unit_price)}</dd></div><div><dt><T>{"Total charges"}</T></dt><dd>{formatPrice(charge.amount)}</dd></div></dl>}
        {form.path.endsWith("/payments")&&<AllocationFields rows={payments} onChange={setPayments} accounts={data.accounts} disabled={busy}/>}
        <button className="primary-btn"><T>{"Save"}</T></button><button type="button" className="secondary-btn" onClick={()=>setForm(null)}><T>{"Cancel"}</T></button>
      </fieldset></form>}
    </section>
    {slip&&<section className="panel financial-document">
      <h2>{business.name}<T>{" / Grinding collection slip"}</T></h2><p>{data.branch} / {slip.invoice_number}</p>
      <p>{slip.customer||"Customer"} / {slip.grain}<T>{" / Received "}</T>{weight(slip.input)}</p>
      <p><T>{"Expected "}</T>{slip.expected||"To be confirmed"}<T>{" / Charge "}</T>{money(slip.total)}<T>{" / Due "}</T>{money(slip.due)}</p>
      <p><T>{status(slip.state)}</T> / <T>{status(slip.payment_status)}</T></p>
      <div className="financial-controls"><button className="secondary-btn" onClick={()=>window.print()}><T>{"Print Slip"}</T></button>{" "}
        <button className="secondary-btn" onClick={()=>setSlip(null)}><T>{"Close Slip"}</T></button></div>
    </section>}
    <section className={slip?"panel financial-controls":"panel financial-document chakki-register"}>
      <h2><T>{"Production and custody register"}</T></h2>
      {data?.today&&<p><T>{"Today's recorded activity / Raw "}</T>{weight(data.today.raw)}<T>{" / Finished "}</T>{weight(data.today.finished)}
        {" / "}<T>{"By-products "}</T>{weight(data.today.byproducts)}<T>{" / Measured loss "}</T>{weight(data.today.loss)}</p>}
      <p><T>{"Raw material "}</T>{weight(batches.reduce((sum,b)=>sum+count("quantity",b.start||[]),0))}<T>{" / Finished "}</T>{weight(batches.reduce((sum,b)=>sum+count("quantity",(b.complete?.outputs||[]).filter(x=>!x.byproduct)),0))}
        {" / "}<T>{"By-products "}</T>{weight(batches.reduce((sum,b)=>sum+count("quantity",(b.complete?.outputs||[]).filter(x=>x.byproduct)),0))}
        {" / "}<T>{"Measured loss "}</T>{weight(batches.reduce((sum,b)=>sum+(b.complete?.normal_loss||0)+(b.complete?.abnormal_loss||0),0))}</p>
      <p><T>{"Grinding orders "}</T>{orders.length}<T>{" / Processed "}</T>{weight(count("output",orders))}<T>{" / Ready to collect "}</T>{orders.filter(item=>item.state==="READY").length}</p>
      {review&&<p><T>{"Grinding revenue "}</T>{money(count("recognized_revenue",orders))}<T>{" / Recorded direct cost "}</T>{money(count("direct_cost",orders))}
        {" / "}<T>{"Provisional grinding profit "}</T>{money(count("provisional_profit",orders))}</p>}
      <details open={route.state?.task==="production"}><summary><T>{"Production tasks and costing ("}</T>{batches.length})</summary>
      {batches.map(b=><article key={b.id}>
        <h3><T>{"Batch #"}</T>{b.id} / <T>{status(b.state)}</T></h3><p>{b.created_at}<T>{" UTC / Employee #"}</T>{b.actor_id}</p>
        <p>{b.note}</p>
        {b.start_event&&<p><T>{"Started "}</T>{b.start_event.created_at}<T>{" UTC / Employee #"}</T>{b.start_event.actor_id}</p>}
        {b.start&&<p>{b.start.map(line=>name(line.product)+" "+weight(line.quantity)).join(" / ")}</p>}
        {b.measure&&!b.complete&&<p><T>{"Measured output "}</T>{b.measure.outputs.map(line=>name(line.product_id)+" "+weight(Number(line.kg)*1000)).join(" / ")}<T>{" / Awaiting approval"}</T></p>}
        {b.complete&&<><p><T>{"Yield "}</T>{b.complete.yield_percent}<T>{"% / Normal loss "}</T>{weight(b.complete.normal_loss)}<T>{" / Abnormal loss "}</T>{weight(b.complete.abnormal_loss)}</p>
          <p><T>{"Approved "}</T>{b.complete_event.created_at}<T>{" UTC / Employee #"}</T>{b.complete_event.actor_id}</p>
          {review&&b.complete.exception&&<p>{b.complete.exception}</p>}
          {review&&<p><T>{b.complete.costs_complete?"Finalized actual costs":"Provisional costs"}</T> / {money(b.complete.cost_per_kg)}<T>{" per kg"}</T></p>}
          <ul>{b.complete.outputs.map(line=><li key={line.product}>{name(line.product)} / {weight(line.quantity)}
            <T>{line.byproduct?" / By-product":""}</T><T>{line.below_cost?" / Selling below weighted cost":""}</T></li>)}</ul></>}
        {b.correct_event&&<p><T>{"Corrected "}</T>{b.correct_event.created_at}<T>{" UTC / Employee #"}</T>{b.correct_event.actor_id} / {b.correct_event.reason}</p>}
        {enter&&b.state==="DRAFT"&&<button className="secondary-btn" disabled={busy} onClick={()=>open("Start Production",`/chakki/batches/${b.id}/start`,[
          ...quantities(b.specification.inputs).map(field=>({...field,optional:false})),reason
        ],{},value=>({inputs:selectedWeights(value,b.specification.inputs),reason:value.reason}))}><T>{"Start Production"}</T></button>}
        {enter&&b.state==="IN_PROGRESS"&&!b.measure&&<button className="secondary-btn" disabled={busy} onClick={()=>measure(b,false)}><T>{"Record Output"}</T></button>}
        {review&&b.state==="IN_PROGRESS"&&<button className="secondary-btn" disabled={busy} onClick={()=>measure(b,true)}><T>{"Complete Batch"}</T></button>}
        {owner&&["IN_PROGRESS","COMPLETED"].includes(b.state)&&<button className="secondary-btn" disabled={busy} onClick={()=>open("Unwind Production",`/chakki/batches/${b.id}/correct`,[reason])}><T>{"Correct Batch"}</T></button>}
      </article>)}</details>
      <label><T>{"Order status"}</T><select value={orderView} onChange={e=>setOrderView(e.target.value)}><option value="pending"><T>{"Pending Orders"}</T></option><option value="READY"><T>{"Customer Collection"}</T></option><option value="all"><T>{"All orders and history"}</T></option></select></label>
      {orders.filter(o=>orderView==="all"||orderView==="READY"?orderView==="all"||o.state==="READY":!["COLLECTED","CANCELLED"].includes(o.state)).map(o=><article className="grinding-order" key={o.id}>
        <h3>{o.customer||"Customer"} · <T>{status(o.state)}</T></h3><p>{o.grain} / {weight(o.input)} / {o.invoice_number}</p>
        <details><summary><T>{"Order details"}</T></summary><p><T>{"Received "}</T>{o.created_at}<T>{" UTC / Employee #"}</T>{o.actor_id}{o.expected&&" / Expected "+o.expected}</p></details>
        <p>{money(o.selling_price)}<T>{" per kg / Charge "}</T>{money(o.total)}<T>{" / Confirmed "}</T>{money(o.confirmed)}<T>{" / Pending "}</T>{money(o.pending)}<T>{" / Due "}</T>{money(o.due)}</p>
        {o.credit_authorized&&<p><T>{"Udhaar authorized / ادھار منظور"}</T></p>}
        {review&&<p><T>{o.costs_complete?"Actual costs complete":"Costing incomplete"}</T><T>{" / Recorded direct cost "}</T>{money(o.direct_cost)}</p>}
        {o.output!=null&&<p><T>{"Output "}</T>{weight(o.output)}{o.returned!=null&&" / Returned "+weight(o.returned)}</p>}
        <button className="secondary-btn" onClick={()=>setSlip(o)}><T>{"Collection Slip"}</T></button>
        {enter&&({RECEIVED:["PROCESSING","CANCELLED"],PROCESSING:["READY","CANCELLED"],READY:["COLLECTED","CANCELLED"]}[o.state]||[]).map(action=>
          <button key={action} className="secondary-btn" disabled={busy} onClick={()=>open(status(action),`/chakki/orders/${o.id}/custody`,[
            ...(action==="READY"?[text("output","Measured output (kg)")]:[]),
            ...(["COLLECTED","CANCELLED"].includes(action)?[text("returned","Returned weight (kg)")]:[]),reason
          ],{action})}><T>{status(action)}</T></button>)}
        {pos&&o.due>o.pending&&!["COLLECTED","CANCELLED"].includes(o.state)&&<button className="secondary-btn" disabled={busy} onClick={()=>{
          setPayments([emptyAllocation()]);open("Record Payment",`/chakki/orders/${o.id}/payments`,[reason]);
        }}><T>{"Record Payment"}</T></button>}
        {(pos||creditManager)&&o.due>o.pending&&!o.credit_authorized&&!["COLLECTED","CANCELLED"].includes(o.state)&&
          <button className="secondary-btn" disabled={busy} onClick={()=>run(async()=>{
            const {data:customers}=await api.get("/udhaar/options");
            open("Authorize grinding Udhaar",`/udhaar/grinding/${o.id}/authorize`,[
              select("customer_id","Credit customer",customers.map(item=>[item.id,item.name+" / "+item.phone])),
              text("ceiling","Credit amount (PKR)"),
              reason
            ],{ceiling:((o.due-o.pending)/100).toFixed(2)},value=>({
              credit:{customer_id:Number(value.customer_id)},
              ceiling:value.ceiling,reason:value.reason
            }));
          })}><T>{"Authorize Udhaar"}</T></button>}
        {review&&["READY","COLLECTED"].includes(o.state)&&<button className="secondary-btn" disabled={busy} onClick={()=>open("Allocate Grinding Costs",`/chakki/orders/${o.id}/costs`,[
          {key:"costs",label:"Posted costs (journal ID, account code, PKR per line)",area:true,optional:true},
          {key:"costs_complete",label:"All actual costs included",check:true},reason
        ],{},value=>({...value,costs:allocations(value.costs||"")}))}><T>{"Allocate Costs"}</T></button>}
      </article>)}
    </section>
  </div>;
}
