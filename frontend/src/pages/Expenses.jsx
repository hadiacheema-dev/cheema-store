// text-localized
import {T} from "../ui/Language";
import {useEffectEvent,useEffect,useRef,useState} from "react";
import {useOutletContext} from "react-router-dom";
import api from "../services/api";
import {formatPrice} from "./inventoryPresentation";
import {business} from "../business";
import "./Purchases.css";
import "./FinancialReports.css";
import {Utensils,Zap,House,Truck,Wrench,ReceiptText} from "lucide-react";

const paidStates={PAID_CASH:"Cash already spent",DIGITAL_CLAIM:"Digital payment awaiting verification",UNPAID:"Not yet paid"};
function amount(value) {
  const digits=BigInt(value).toString().padStart(3,"0");
  return formatPrice(digits.slice(0,-2)+"."+digits.slice(-2));
}
const initial = {category_id:"",account_id:"",amount:"",description:"",notes:"",state:"PAID_CASH",reference:"",classification:"OPERATING"};
const newCategory = {name:"",urdu:"",account_code:"",active:true};
const status = value => value.replaceAll("_"," ");
const displayDate = new Intl.DateTimeFormat("en-PK",{dateStyle:"medium",timeStyle:"short",timeZone:"Asia/Karachi"});
const date = value => displayDate.format(new Date(value.replace(" ","T")+"Z"));
const encode = file => new Promise((resolve,reject) => {
  if (!file || file.size>4194304) { reject(new Error("Choose a receipt up to 4 MiB.")); return; }
  const reader=new FileReader();
  reader.onload=()=>resolve(reader.result.split(",")[1]);
  reader.onerror=reject;
  reader.readAsDataURL(file);
});

export default function Expenses() {
  const employee=useOutletContext();
  const can=grant=>employee.permissions.includes(grant);
  const review=can("expense_review"), enter=can("expense_entry"), admin=can("expense_admin");
  const [mode,setMode]=useState(enter?"record":"register");
  const [options,setOptions]=useState(null);
  const [form,setForm]=useState(initial);
  const [file,setFile]=useState(null);
  const [fileVersion,setFileVersion]=useState(0);
  const [filter,setFilter]=useState({});
  const [register,setRegister]=useState(null);
  const [dashboard,setDashboard]=useState(null);
  const [action,setAction]=useState(null);
  const [category,setCategory]=useState(newCategory);
  const [policy,setPolicy]=useState({employee:"",limit_amount:"",require_approval:true,require_receipt:false});
  const [error,setError]=useState("");
  const [notice,setNotice]=useState("");
  const [busy,setBusy]=useState(false);
  const lock=useRef(false), operation=useRef(null);
  async function run(task) {
    if(lock.current) return;
    lock.current=true; setBusy(true); setError(""); setNotice("");
    try { await task(); }
    catch(failure) { setError(failure.response?.data?.error?.message || "Unable to complete the request. Check the local system and try again."); }
    finally { lock.current=false; setBusy(false); }
  }
  async function loadOptions(){setOptions((await api.get("/expenses/options",{timeout:10000})).data);}
  async function list(page=1){setRegister((await api.get("/expenses",{params:{...Object.fromEntries(Object.entries(filter).filter(([,value])=>value)),page},timeout:10000})).data);}
  async function loadDashboard(){
    const values=await Promise.all(employee.branches.map(branch=>api.get("/expenses/dashboard",{headers:{"X-Branch-Id":branch.id},timeout:10000})));
    setDashboard(values.map(result=>result.data));
  }
  async function write(url,body){
    const signature=JSON.stringify([url,body]);
    if(operation.current?.signature!==signature) operation.current={signature,id:crypto.randomUUID()};
    const result=await api.post(url,{...body,operation_id:operation.current.id},{timeout:10000});
    operation.current=null;
    return result.data;
  }
  const initialize=useEffectEvent(()=>{if(enter||review) run(async()=>{await loadOptions(); if(!enter) await list();});});
  useEffect(()=>{initialize();},[enter,review]);
  function switchMode(next){
    setMode(next); setError(""); setNotice("");
    if(next==="register") run(()=>list());
    if(next==="dashboard") run(loadDashboard);
  }
  async function download(path,name,params){
    const {data}=await api.get(path,{params,responseType:"blob",timeout:10000});
    const url=URL.createObjectURL(data);
    const anchor=document.createElement("a"); anchor.href=url; anchor.download=name; anchor.click();
    setTimeout(()=>URL.revokeObjectURL(url),1000);
  }
  function choices(row){
    const result=[];
    if(row.approval==="PENDING" && (admin || row.actor_id!==employee.id)) result.push("APPROVE","REJECT");
    if(["UNPAID","PAYMENT_REJECTED"].includes(row.payment) && !["REJECTED","CORRECTED"].includes(row.approval)) result.push("SUBMIT_PAYMENT");
    if(row.payment==="PENDING_VERIFICATION") result.push("CONFIRM_PAYMENT","REJECT_PAYMENT");
    if(row.approval==="APPROVED" && row.payment!=="PENDING_VERIFICATION") result.push("CORRECT");
    if(["REJECTED","CORRECTED"].includes(row.approval) && row.payment==="CONFIRMED") result.push("RECOVER");
    return result;
  }
  const bind=(state,set,key)=>({value:state[key]??"",onChange:event=>set({...state,[key]:event.target.value})});
  const check=(state,set,key)=>({checked:state[key],onChange:event=>set({...state,[key]:event.target.checked})});
  if(!enter&&!review) return <section className="panel"><h1><T>{"Expense Register"}</T></h1><p><T>{"Expense access requires permission."}</T></p></section>;
  return <div className="purchase-page">
    <section className="panel financial-controls">
      <h1><T>Expenses</T></h1>
      <p>{options?.branch}</p>
      <nav className="financial-buttons">
        {enter&&<button className="secondary-btn" disabled={busy} onClick={()=>switchMode("record")}><T>{"Record Expense"}</T></button>}
        <button className="secondary-btn" disabled={busy} onClick={()=>switchMode("register")}><T>{"Expense History"}</T></button>
        {review&&<button className="secondary-btn" disabled={busy} onClick={()=>switchMode("dashboard")}><T>{"Expense Dashboard"}</T></button>}
        {admin&&<button className="secondary-btn" disabled={busy} onClick={()=>switchMode("settings")}><T>{"Categories and Policies"}</T></button>}
      </nav>
      {busy&&<p role="status"><T>{"Working…"}</T></p>}{notice&&<p role="status"><T>{notice}</T></p>}
      {error&&<p role="alert"><T>{error}</T> <span lang="ur" dir="rtl">دوبارہ کوشش کریں۔</span></p>}
    </section>
    {mode==="record"&&options&&<section className="panel">
      <h2><T>{"Record Expense "}</T><small lang="ur" dir="rtl">خرچ درج کریں</small></h2>
      <div className="expense-quick-categories" role="group" aria-label="Expense category">
        {[["Worker meals",/employee meals/i,Utensils],["Electricity",/electricity/i,Zap],["Rent",/rent/i,House],
          ["Transport",/transport/i,Truck],["Maintenance",/maintenance|repairs/i,Wrench],["Other expenses",/miscellaneous/i,ReceiptText]].map(([label,pattern,Icon])=>{
            const category=options.categories.find(c=>c.active&&pattern.test(c.name));
            return category&&<button key={label} type="button" aria-pressed={String(form.category_id)===String(category.id)}
              onClick={()=>setForm({...form,category_id:String(category.id)})}><Icon size={22} aria-hidden="true"/><T>{label}</T></button>;
        })}
      </div>
      <form onSubmit={event=>{event.preventDefault();run(async()=>{
        const result=await write("/expenses",{...form,category_id:Number(form.category_id),account_id:Number(form.account_id),
          receipt:file?await encode(file):null});
        setForm(initial);setFile(null);setFileVersion(value=>value+1);setNotice("Expense #"+result.id+" recorded.");
      });}}>
        <fieldset className="purchase-fields" disabled={busy}>
          <label><T>{"Expense category"}</T><select required {...bind(form,setForm,"category_id")}><option value=""><T>{"Choose"}</T></option>
            {options.categories.filter(item=>item.active).map(item=><option key={item.id} value={item.id}>{item.name} / {item.urdu}</option>)}</select></label>
          <label><T>{"Amount (PKR)"}</T><input required inputMode="decimal" pattern="[0-9]+([.][0-9]{1,2})?" {...bind(form,setForm,"amount")}/></label>
          <label><T>{"Description"}</T><input required maxLength={200} {...bind(form,setForm,"description")}/></label>
          <label><T>{"Payment status"}</T><select value={form.state} onChange={event=>setForm({...form,state:event.target.value,account_id:""})}>
            {Object.entries(paidStates).map(([value,label])=><option key={value} value={value}><T>{label}</T></option>)}</select></label>
          <label><T>{"Paying account"}</T><select required {...bind(form,setForm,"account_id")}><option value=""><T>{"Choose"}</T></option>
            {options.accounts.filter(item=>form.state==="UNPAID"||(form.state==="PAID_CASH")===(item.method==="CASH")).map(item=>
              <option key={item.id} value={item.id}>{item.name} / {item.method}</option>)}</select></label>
          {form.state==="DIGITAL_CLAIM"&&<label><T>{"Transaction reference"}</T><input required maxLength={100} {...bind(form,setForm,"reference")}/></label>}
          <label><T>{"Receipt (PDF, PNG or JPEG, up to 4 MiB)"}</T><input key={fileVersion} required={options.require_receipt} type="file"
            accept="application/pdf,image/png,image/jpeg" onChange={event=>setFile(event.target.files[0]||null)}/></label>
          <details className="form-advanced"><summary><T>{"Additional notes and classification"}</T></summary>
          <label><T>{"Additional notes"}</T><input maxLength={500} {...bind(form,setForm,"notes")}/></label>
          <label><input type="checkbox" checked={form.classification==="REVIEW"} onChange={event=>
            setForm({...form,classification:event.target.checked?"REVIEW":"OPERATING"})}/><T>{" Machinery purchase or other item requiring classification"}</T></label>
          </details>
          <button className="primary-btn"><T>{"Save Expense"}</T></button>
        </fieldset>
      </form>
    </section>}
    {mode==="register"&&<section className="panel financial-document">
      <header><p>{business.name}</p><h2><T>{"Expense History "}</T><small lang="ur" dir="rtl">اخراجات کی تفصیل</small></h2><p>{options?.branch}<T>{" / Pakistan time"}</T></p></header>
      <form className="financial-controls" onSubmit={event=>{event.preventDefault();run(()=>list());}}>
        <fieldset className="purchase-fields" disabled={busy}>
          <label><T>{"Search"}</T><input {...bind(filter,setFilter,"search")}/></label>
          <label><T>{"From"}</T><input type="date" {...bind(filter,setFilter,"start")}/></label>
          <label><T>{"Through"}</T><input type="date" {...bind(filter,setFilter,"end")}/></label>
          <label><T>{"Sort"}</T><select {...bind(filter,setFilter,"sort")}><option value=""><T>{"Newest"}</T></option><option value="oldest"><T>{"Oldest"}</T></option><option value="amount"><T>{"Highest amount"}</T></option></select></label>
          <label><T>{"Category"}</T><select {...bind(filter,setFilter,"category_id")}><option value=""><T>{"All"}</T></option>{options?.categories.map(item=><option key={item.id} value={item.id}>{item.name}</option>)}</select></label>
          {review&&<label><T>{"Employee"}</T><select {...bind(filter,setFilter,"employee_id")}><option value=""><T>{"All"}</T></option>{options?.employees.map(item=><option key={item.id} value={item.id}>{item.full_name}</option>)}</select></label>}
          <button className="secondary-btn"><T>{"Apply Filters"}</T></button>
        </fieldset>
      </form>
      {review&&<div className="financial-controls financial-buttons">
        <button className="secondary-btn" onClick={()=>window.print()}><T>{"Print Current Page"}</T></button>
        <button className="secondary-btn" disabled={busy} onClick={()=>run(()=>download("/expenses","expenses.csv",
          {...Object.fromEntries(Object.entries(filter).filter(([,value])=>value)),export:"csv"}))}><T>{"Export CSV"}</T></button>
      </div>}
      <div className="purchase-table"><table><thead><tr>{["ID","Pakistan time","Category","Description","Amount","Method","Employee","Approval","Payment","Receipt"].map(title=><th key={title}><T>{title}</T></th>)}</tr></thead>
        <tbody>{register?.records.map(row=><tr key={row.id}>
          {[row.id,date(row.created_at),row.category_name+" / "+row.category_urdu,row.description,amount(row.amount),status(row.method),
            row.employee_name,status(row.approval),status(row.payment)].map((value,index)=><td key={index}>{value}</td>)}
          <td><T>{row.receipt_available?<button className="secondary-btn" disabled={busy} onClick={()=>run(()=>download(`/expenses/${row.id}/receipt`,"receipt-"+row.id+"."+row.receipt_extension))}><T>{"Download"}</T></button>:"None"}</T></td>
        </tr>)}</tbody></table></div>
      {!register?.records.length&&<p><T>{"No expenses match."}</T></p>}
      <div className="financial-controls financial-buttons">
        {register?.page>1&&<button className="secondary-btn" disabled={busy} onClick={()=>run(()=>list(register.page-1))}><T>{"Previous"}</T></button>}
        {register?.page*25<register?.total&&<button className="secondary-btn" disabled={busy} onClick={()=>run(()=>list(register.page+1))}><T>{"Next"}</T></button>}
      </div>
      {review&&register?.records.map(row=>(choices(row).length>0||row.events.length>0)&&<details key={row.id} className="financial-controls">
        <summary><T>{"Expense #"}</T>{row.id}<T>{" / Decisions and audit"}</T></summary>
        <ul>{row.events.map(event=><li key={event.id}>{date(event.created_at)}<T>{" / employee "}</T>{event.actor_id} / <T>{status(event.action)}</T> / {event.reason}</li>)}</ul>
        <button className="secondary-btn" type="button" disabled={busy||!choices(row).length} onClick={()=>setAction({id:row.id,action:choices(row)[0],reason:"",reference:"",checked:false,classification:""})}><T>{"Review Expense"}</T></button>
        {action?.id===row.id&&<form onSubmit={event=>{event.preventDefault();run(async()=>{
          const {id,classification,...body}=action;
          await write(`/expenses/${id}/decisions`,{...body,classification:classification||null});
          setAction(null);await list(register.page);setNotice("Decision recorded.");
        });}}><fieldset className="purchase-fields" disabled={busy}>
          <label><T>{"Action"}</T><select {...bind(action,setAction,"action")}>{choices(row).map(item=><option key={item} value={item}>{item}</option>)}</select></label>
          <label><T>{"Reason"}</T><input required maxLength={200} {...bind(action,setAction,"reason")}/></label>
          <label><T>{"Evidence reference"}</T><input maxLength={100} {...bind(action,setAction,"reference")}/></label>
          {admin&&action.action==="APPROVE"&&<label><T>{"Classification"}</T><select {...bind(action,setAction,"classification")}>
            <option value=""><T>{"Keep operating unless review is required"}</T></option><option value="OPERATING"><T>{"Operating"}</T></option><option value="CAPITAL"><T>{"Capital asset"}</T></option></select></label>}
          <label><input type="checkbox" {...check(action,setAction,"checked")}/><T>{"I checked the payment or recovery evidence"}</T></label>
          <button className="primary-btn"><T>{"Save Decision"}</T></button>
        </fieldset></form>}
      </details>)}
    </section>}
    {mode==="dashboard"&&<section className="panel"><h2><T>{"Expense Dashboard"}</T></h2>
      {dashboard?.map(item=><article key={item.branch}><h3>{item.branch}</h3>
        <p><T>{"Today "}</T>{amount(item.today)}<T>{" / This month "}</T>{amount(item.monthly)}<T>{" / Pending approvals "}</T>{item.pending}<T>{" / Unverified payments "}</T>{item.unverified}</p>
        {["category","employee","method"].map(key=><details key={key}><summary><T>{"Month by "}</T><T>{key}</T></summary>
          <ul>{Object.entries(item[key]).map(([label,value])=><li key={label}><T>{label}</T> / {amount(value)}</li>)}</ul></details>)}
      </article>)}</section>}
    {mode==="settings"&&options&&<section className="panel">
      <h2><T>{"Categories and Policies"}</T></h2>
      <form onSubmit={event=>{event.preventDefault();run(async()=>{
        const {id,...body}=category;
        await (id?api.put("/expenses/categories/"+id,body):api.post("/expenses/categories",body));
        setCategory(newCategory);await loadOptions();setNotice("Category saved.");
      });}}><fieldset className="purchase-fields" disabled={busy}>
        <label><T>{"Existing category"}</T><select value={category.id||""} onChange={event=>setCategory(options.categories.find(item=>item.id===Number(event.target.value))||newCategory)}>
          <option value=""><T>{"New category"}</T></option>{options.categories.map(item=><option key={item.id} value={item.id}>{item.name}</option>)}</select></label>
        <label><T>{"English name"}</T><input required {...bind(category,setCategory,"name")}/></label><label><T>{"Urdu name"}</T><input lang="ur" dir="rtl" required {...bind(category,setCategory,"urdu")}/></label>
        <label><T>{"Expense account"}</T><select required {...bind(category,setCategory,"account_code")}><option value=""><T>{"Choose"}</T></option>
          {Object.entries(options.accounts_map).map(([code,name])=><option key={code} value={code}><T>{name}</T></option>)}</select></label>
        <label><input type="checkbox" checked={Boolean(category.active)} onChange={event=>setCategory({...category,active:event.target.checked})}/><T>{"Active"}</T></label>
        <button className="primary-btn"><T>{"Save Category"}</T></button>
      </fieldset></form>
      <form onSubmit={event=>{event.preventDefault();run(async()=>{
        const {employee,limit_amount,...body}=policy;
        await api.put("/expenses/policies/"+employee,{...body,limit_amount:limit_amount||null});await loadOptions();setNotice("Policy saved.");
      });}}><fieldset className="purchase-fields" disabled={busy}>
        <label><T>{"Employee"}</T><select required value={policy.employee} onChange={event=>{
          const item=options.employees.find(row=>row.id===Number(event.target.value));
          setPolicy({employee:event.target.value,limit_amount:item?.limit_amount!=null?(item.limit_amount/100).toFixed(2):"",
            require_approval:item?.require_approval==null||Boolean(item.require_approval),require_receipt:Boolean(item?.require_receipt)});
        }}><option value=""><T>{"Choose"}</T></option>{options.employees.map(item=><option key={item.id} value={item.id}>{item.full_name}</option>)}</select></label>
        <label><T>{"Approval limit (PKR)"}</T><input inputMode="decimal" {...bind(policy,setPolicy,"limit_amount")}/></label>
        <label><input type="checkbox" {...check(policy,setPolicy,"require_approval")}/><T>{"Always require approval"}</T></label>
        <label><input type="checkbox" {...check(policy,setPolicy,"require_receipt")}/><T>{"Require a receipt"}</T></label>
        <button className="primary-btn"><T>{"Save Policy"}</T></button>
      </fieldset></form>
    </section>}
  </div>;
}
