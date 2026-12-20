// text-localized
import {T} from "../ui/Language";
import {useEffectEvent,useEffect,useRef,useState} from "react";
import {useOutletContext} from "react-router-dom";
import api from "../services/api";
import {business} from "../business";
import {formatPrice} from "./inventoryPresentation";
import "./Purchases.css";
import "./FinancialReports.css";

const faces=[5000,1000,500,100,75,50,20,10,5,2,1];
const label=value=>value.replaceAll("_"," ").toLowerCase().replace(/^./,text=>text.toUpperCase());
const dateFormat=new Intl.DateTimeFormat("en-PK",{dateStyle:"medium",timeStyle:"short",timeZone:"Asia/Karachi"});
const stamp=value=>dateFormat.format(new Date(value.replace(" ","T")+"Z"));
function money(value) {
  if(value==null) return "—";
  const number=BigInt(value);
  const digits=(number<0n?-number:number).toString().padStart(3,"0");
  return formatPrice((number<0n?"-":"")+digits.slice(0,-2)+"."+digits.slice(-2));
}
const summaryKeys={
  recognized_revenue:"Recognized sales revenue",confirmed_receipts:"Confirmed customer receipts",cogs:"Cost of goods sold",
  gross_profit:"Gross profit",operating_expenses:"Recorded operating expenses",salary_expense:"Accrued salary expense",
  salary_payments:"Confirmed salary payments",supplier_payments:"Confirmed supplier payments",owner_withdrawals:"Owner withdrawals",
  net_profit:"Provisional net profit or loss",pending_digital:"Pending digital customer payments",pending_refunds:"Pending refunds",pending_outgoing:"Pending supplier, payroll and expense payments",
  funds_in_transit:"Funds in transit"
};
const reason={key:"reason",title:"Reason"};
const amount={key:"actual",title:"Actual (PKR)",decimal:true};
const yes=(title,key)=>({key,title,type:"checkbox"});
const ref={key:"reference",title:"Statement reference"};
const input=(title,key,optional=false)=>({key,title,optional});
const toFile=file=>new Promise((resolve,reject)=>{
  if(!file||file.size>4194304){reject(new Error("Choose a file up to 4 MiB."));return;}
  const reader=new FileReader();
  reader.onload=()=>resolve(reader.result.split(",")[1]);reader.onerror=reject;reader.readAsDataURL(file);
});
function Fields({fields,data,change}) {
  return fields.map(field=><label key={field.key}><T>{field.title}</T>
    {field.options?<select value={data[field.key]??""} required={!field.optional} onChange={e=>change(field.key,e.target.value)}>
      <option value=""><T>{"Choose"}</T></option>{field.options.map(([id,name])=><option key={id} value={id}><T>{name}</T></option>)}
    </select>:field.type==="checkbox"?<input type="checkbox" checked={!!data[field.key]} required={!field.optional}
      onChange={e=>change(field.key,e.target.checked)}/>:field.type==="file"?<input type="file" accept="image/png,image/jpeg,application/pdf"
        onChange={e=>change(field.key,e.target.files[0]||null)}/>:<input required={!field.optional} maxLength={300} value={data[field.key]??""}
      inputMode={field.decimal?"decimal":undefined} pattern={field.decimal?"[0-9]+([.][0-9]{1,2})?":undefined}
      onChange={e=>change(field.key,e.target.value)}/>}
  </label>);
}

export default function DailyClosing(){
  const employee=useOutletContext();
  const can=key=>employee.permissions.includes(key);
  const submit=can("closing_submit"),review=can("closing_review"),owner=employee.role==="OWNER";
  const initialBranch=String(api.defaults.headers.common["X-Branch-Id"]||employee.branches[0]?.id||"");
  const [branch,setBranch]=useState(initialBranch),[day,setDay]=useState(""),[data,setData]=useState(null);
  const [form,setForm]=useState(null),[countMode,setCountMode]=useState(false),[denoms,setDenoms]=useState({});
  const [error,setError]=useState(""),[notice,setNotice]=useState(""),[busy,setBusy]=useState(false);
  const lock=useRef(false),operation=useRef(null);
  async function load(branchScope=branch,dateScope=day){
    const {data}=await api.get("/closing",{params:{day:dateScope||undefined,branch_id:branchScope==="all"?undefined:branchScope,
      consolidated:branchScope==="all"},timeout:30000});
    setData(data);
    if(!dateScope)setDay(data.day);
  }
  async function run(action){
    if(lock.current)return;
    lock.current=true;setBusy(true);setError("");setNotice("");
    try{await action();}
    catch(failure){setError(failure.response?.data?.error?.message||failure.message||"Unable to reach the local system.");}
    finally{lock.current=false;setBusy(false);}
  }
  const initialize=useEffectEvent(()=>{if(submit||review)run(()=>load());});
  useEffect(()=>{initialize();},[submit,review]);
  function open(branchId,path,title,fields,values={},convert=value=>value,method="post"){
    setForm({branchId,path,title,fields,values,convert,method});setCountMode(false);setDenoms({});setError("");
  }
  async function save(event){
    event.preventDefault();
    await run(async()=>{
      let body=await form.convert(form.values);
      if(form.path.endsWith("/counts")&&countMode){
        body={...body,actual:null,denominations:Object.fromEntries(Object.entries(denoms).filter(([,value])=>value!=="").map(([key,value])=>[key,Number(value)]))};
      }
      if(form.method==="put"){
        await api.put(form.path,body,{params:{branch_id:form.branchId},timeout:10000});
      }else{
        const signature=JSON.stringify([form.branchId,form.path,body]);
        if(operation.current?.signature!==signature)operation.current={signature,id:crypto.randomUUID()};
        await api.post(form.path,{...body,operation_id:operation.current.id},{params:{branch_id:form.branchId},timeout:10000});
        operation.current=null;
      }
      setForm(null);setNotice("Closing record saved.");await load();
    });
  }
  async function attachment(branchId,id){
    const response=await api.get(`/closing/statements/${id}/attachment`,{params:{branch_id:branchId},responseType:"blob"});
    const ext={"image/png":"png","image/jpeg":"jpg","application/pdf":"pdf"}[response.data.type]||"bin";
    const url=URL.createObjectURL(response.data),link=document.createElement("a");
    link.href=url;link.download=`statement-${id}.${ext}`;link.click();setTimeout(()=>URL.revokeObjectURL(url),1000);
  }
  const totalCount=Object.entries(denoms).reduce((sum,[face,count])=>sum+BigInt(face)*100n*BigInt(/^\d+$/.test(count)?count:0),0n);
  if(!submit&&!review)return <section className="panel"><h1><T>{"Daily Closing"}</T></h1><p><T>{"Closing access requires permission."}</T></p></section>;
  return <div className="purchase-page">
    <section className="panel financial-controls">
      <h1><T>{"Daily Closing "}</T><small lang="ur" dir="rtl">روزانہ حساب بندی</small></h1>
      <p className="workflow-help"><T>{"Count the notes and coins in your drawer. Enter your own count before checking the expected amount."}</T></p>
      <form onSubmit={event=>{event.preventDefault();setForm(null);run(()=>load());}}>
        <fieldset className="purchase-fields" disabled={busy}>
          <label><T>{"Business date (Pakistan)"}</T><input type="date" required value={day} onChange={e=>setDay(e.target.value)}/></label>
          <label><T>{"Branch"}</T><select value={branch} onChange={e=>setBranch(e.target.value)}>
            {employee.branches.map(item=><option key={item.id} value={item.id}>{item.name}</option>)}
            {review&&<option value="all"><T>{"Consolidated (connected database)"}</T></option>}
          </select></label>
          <button className="primary-btn"><T>{"View Closings"}</T></button>
          {review&&<button type="button" className="secondary-btn" onClick={()=>window.print()}><T>{"Print Closing Report"}</T></button>}
        </fieldset>
      </form>
      {busy&&<p role="status"><T>{"Working..."}</T></p>}{notice&&<p role="status"><T>{notice}</T></p>}{error&&<p role="alert"><T>{error}</T></p>}
      {form&&<form onSubmit={save}>
        <fieldset className="purchase-fields" disabled={busy}><legend><T>{form.title}</T></legend>
          {form.path.endsWith("/counts")&&<label><input type="checkbox" checked={countMode} onChange={e=>setCountMode(e.target.checked)}/><T>{"Count by denomination"}</T></label>}
          <Fields fields={form.fields.filter(field=>!(countMode&&form.path.endsWith("/counts")&&field.key==="actual"))}
            data={form.values} change={(key,value)=>setForm({...form,values:{...form.values,[key]:value}})}/>
          {countMode&&form.path.endsWith("/counts")&&<><div className="purchase-fields">
            {faces.map(face=><label key={face}><T>{"PKR "}</T>{face}<input type="number" min={0} max={1000000} step={1}
              value={denoms[face]??""} onChange={e=>setDenoms({...denoms,[face]:e.target.value})}/></label>)}
          </div><p><T>{"Count total "}</T>{money(totalCount)}</p></>}
          <button className="primary-btn"><T>{"Save"}</T></button><button type="button" className="secondary-btn" onClick={()=>setForm(null)}><T>{"Cancel"}</T></button>
        </fieldset>
      </form>}
    </section>
    {data&&<section className="panel financial-document">
      <h2>{business.name}<T>{" / Daily Closing Report"}</T></h2><p>{data.day}<T>{" Pakistan business date"}</T></p>
      {data.consolidated&&<p><T>{"Includes only authorized branches in the connected database. Separate offline databases are not synchronized."}</T></p>}
      {data.totals&&<section><h3><T>{"Consolidated closing totals"}</T></h3>
        <p><T>{"Missing "}</T>{data.totals.missing}<T>{" / Pending approval "}</T>{data.totals.pending}<T>{" / Digital unresolved "}</T>{data.totals.digital_unresolved}
          {" / "}<T>{"Shortages "}</T>{money(data.totals.shortage)}<T>{" / Surpluses "}</T>{money(data.totals.surplus)}</p>
        <dl className="financial-cards">{Object.entries(summaryKeys).map(([key,title])=><div key={key}><dt><T>{title}</T></dt>
          <dd>{money(data.totals.financial[key]??"0")}</dd></div>)}</dl>
      </section>}
      {data.branches.map(item=>{
        const branchId=item.branch.id;
        const allCounts=item.registers.flatMap(drawer=>(drawer.session?.counts||[]).filter(count=>count.difference!=null&&count.difference!=="0")
          .map(count=>({drawer,session:drawer.session,count})));
        return <article key={branchId}>
          <h3>{item.branch.name}</h3>
          <p><T>{"Missing register closings "}</T>{item.registers.filter(drawer=>!drawer.session||["OPEN","REOPENED"].includes(drawer.session.state)).length}
            {" / "}<T>{"Pending approval "}</T>{item.registers.filter(drawer=>["SUBMITTED","UNDER_REVIEW"].includes(drawer.session?.state)).length}
            {review&&" / Digital accounts unresolved "+item.digital.filter(account=>account.status!=="MATCHED").length}</p>
          {item.financial&&<details><summary><T>Detailed figures</T></summary><p><T>{"Profit reflects recognized activity. Cash availability comes from the funds and count sections."}</T></p>
            <dl className="financial-cards">{Object.entries(summaryKeys).map(([key,title])=><div key={key}><dt><T>{title}</T></dt><dd>{money(item.financial[key]??"0")}</dd></div>)}</dl>
            <p><T>{"Profit is provisional while Chakki production costing and other records are incomplete."}</T></p></details>}
          {!item.registers.length&&<p><T>{"No available registers."}</T></p>}
          {item.registers.map(drawer=>{
            const session=drawer.session,count=session?.counts[0];
            const reviewActions=session?.state==="SUBMITTED"?["UNDER_REVIEW","REOPENED"]:session?.state==="UNDER_REVIEW"?["APPROVED","REOPENED"]:
              session?.state==="APPROVED"&&owner?["REOPENED"]:[];
            return <section key={drawer.id}>
              <h4>{drawer.name} / <T>{session?label(session.state):"Missing opening"}</T></h4>
              {session&&<><p><T>{"Responsible employee #"}</T>{session.employee_id} / {stamp(session.opened_at)} / <T>{label(session.opening_basis)}</T><T>{" / Opening "}</T>{money(session.opening)}</p>
                {session.ledger_opening!=null&&<p><T>{"Recorded opening "}</T>{money(session.ledger_opening)}<T>{" / Verified opening less ledger "}</T>{money(session.opening_difference)}</p>}
                {(session.expected!=null||count)&&<dl className="closing-summary">
                  {session.expected!=null&&<div><dt><T>{"Expected cash"}</T></dt><dd>{money(session.expected)}</dd></div>}
                  {count&&<div><dt><T>{"Actual counted cash"}</T></dt><dd>{money(count.actual)}</dd></div>}
                  {count?.difference!=null&&<div className={BigInt(count.difference)<0n?"negative":""}><dt><T>{BigInt(count.difference)<0n?"Shortage":BigInt(count.difference)>0n?"Surplus":"Difference"}</T></dt><dd>{money(count.difference)}</dd></div>}
                </dl>}
                {session.late&&<p role="status"><T>{"New activity after submission. Review and recount before approval."}</T></p>}
                <details><summary><T>{"Closing history"}</T></summary>
                  {session.expected!=null&&<p><T>{"Cash in "}</T>{money(session.movements.in)}<T>{" / Cash out "}</T>{money(session.movements.out)}</p>}
                  {session.events.map(event=><p key={event.id}>{stamp(event.created_at)} / {event.employee} / <T>{label(event.state)}</T> / {event.reason}</p>)}
                  {session.counts.map(entry=><p key={entry.id}>{stamp(entry.created_at)}<T>{" / Count "}</T>{money(entry.actual)}
                    {entry.expected!=null&&" / Expected at submission "+money(entry.expected)} {entry.reason}</p>)}
                  {session.movements&&<ul>{Object.entries(session.movements.groups).map(([key,value])=><li key={key}><T>{label(key)}</T> / {money(value)}</li>)}</ul>}
                </details></>}
              <div className="financial-controls financial-buttons">
                {owner&&drawer.active&&<button className="secondary-btn" disabled={busy} onClick={()=>open(branchId,`/closing/registers/${drawer.id}/assignment`,
                  "Manage register assignment",[{key:"employee_id",title:"Employee",options:item.employees.map(e=>[e.id,e.full_name])},
                    {key:"assigned",title:"Assign register (clear to remove)",type:"checkbox",optional:true}],
                    {assigned:true},value=>({employee_id:Number(value.employee_id),assigned:!!value.assigned}),"put")}><T>{"Assign Register"}</T></button>}
                {!session&&drawer.active&&submit&&<button className="primary-btn" disabled={busy} onClick={()=>open(branchId,"/closing/open","Open register",[
                  {...amount,title:drawer.carry==null?"Verified opening cash (PKR)":"Opening cash override (leave blank to carry "+money(drawer.carry)+")",optional:drawer.carry!=null},
                  ...(owner?[{key:"employee_id",title:"Responsible employee",optional:true,options:item.employees.filter(e=>drawer.assignees.includes(e.id)).map(e=>[e.id,e.full_name])}]:[]),
                  yes("I verified opening cash","verified"),reason
                ],{actual:""},value=>({...value,account_id:drawer.id,day:data.day,actual:value.actual||null,employee_id:value.employee_id?Number(value.employee_id):null}))}><T>{"Open Register"}</T></button>}
                {session&&submit&&(owner||session.employee_id===employee.id)&&["OPEN","REOPENED"].includes(session.state)&&
                  <button className="primary-btn" disabled={busy} onClick={()=>open(branchId,`/closing/${session.id}/counts`,"Submit blind count",[
                    amount,input("Possible discrepancy explanation","difference_reason",true),input("Evidence reference","evidence",true),reason
                  ])}><T>{"Submit Count"}</T></button>}
                {review&&reviewActions.map(state=><button className="secondary-btn" disabled={busy} key={state}
                  onClick={()=>open(branchId,`/closing/${session.id}/review`,label(state),[reason],{state})}><T>{label(state)}</T></button>)}
                {owner&&session?.state==="APPROVED"&&count?.difference!=null&&count.difference!=="0"&&!count.classification&&
                  <button className="secondary-btn" disabled={busy} onClick={()=>open(branchId,`/closing/${session.id}/resolve`,"Resolve discrepancy",[
                    {key:"classification",title:"Authorize resolution",options:[["NO_POST","Document resolution without posting"],["POST_VARIANCE","Post cash variance"]]},
                    input("Investigation evidence","evidence"),reason
                  ])}><T>{"Resolve Discrepancy"}</T></button>}
              </div>
            </section>;
          })}
          {review&&<>
            <h4><T>{"Cash shortage and surplus register"}</T></h4>
            {allCounts.length===0?<p><T>{"No recorded discrepancies."}</T></p>:<ul>{allCounts.map(({drawer,session,count})=><li key={count.id}>
              {drawer.name}<T>{" / Employee #"}</T>{session.employee_id} / <T>{BigInt(count.difference)<0n?"Shortage":"Surplus"}</T> {money(count.difference)}
              {" / "}{count.reason} {count.evidence&&" / "+count.evidence} / <T>{count.classification?label(count.classification):"Unresolved"}</T>
            </li>)}</ul>}
            <details><summary><T>{"Digital statement reconciliation"}</T></summary>
            {item.digital.map(account=><section key={account.account_id}>
              <strong>{account.name} / <T>{label(account.status)}</T></strong>
              <p><T>{"Recorded opening "}</T>{money(account.opening)} {!account.opening_verified&&"(opening unverified)"}<T>{" / Confirmed in "}</T>{money(account.incoming)}
                {" / "}<T>{"Confirmed out "}</T>{money(account.outgoing)}<T>{" / Expected "}</T>{money(account.expected)}<T>{" / Actual "}</T>{money(account.observation?.actual)}
                {" / "}<T>{"Difference "}</T>{money(account.difference)}</p>
              {account.observation&&<p><T>{"Statement "}</T>{account.observation.reference} / {stamp(account.observation.created_at)}<T>{" / Reviewer #"}</T>{account.observation.actor_id}</p>}
              <div className="financial-controls financial-buttons">
                <button className="secondary-btn" disabled={busy} onClick={()=>open(branchId,"/closing/statements","Verify digital statement",[
                  amount,ref,reason,yes("I checked this statement","checked"),{key:"attachment",title:"Optional PDF, PNG or JPEG",type:"file"}
                ],{},async value=>({...value,account_id:account.account_id,day:data.day,attachment:value.attachment?await toFile(value.attachment):null}))}><T>{"Record Statement"}</T></button>
                {account.observation?.has_attachment&&<button className="secondary-btn" disabled={busy} onClick={()=>run(()=>attachment(branchId,account.observation.id))}><T>{"Download Evidence"}</T></button>}
              </div>
            </section>)}</details>
          </>}
        </article>;
      })}
    </section>}
  </div>;
}
