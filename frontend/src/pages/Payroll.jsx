// text-localized
import {T} from "../ui/Language";
import {useEffectEvent,useEffect,useRef,useState} from "react";
import {useOutletContext} from "react-router-dom";
import api from "../services/api";
import {business} from "../business";
import {formatPrice} from "./inventoryPresentation";
import "./Purchases.css";
import "./FinancialReports.css";

const input = (key,title,options={}) => ({key,title,...options});
const selection = (key,title,options) => input(key,title,{options});
const number = (key,title) => input(key,title,{type:"number"});
const amount = (key,title,optional=false) => input(key,title,{decimal:true,optional});
const date = (key,title) => input(key,title,{type:"date"});
const checked = (key,title) => input(key,title,{type:"checkbox"});
const reason = input("reason","Reason");
const methods = ["CASH","JAZZCASH","EASYPAISA","BANK_TRANSFER"];
function money(value) {
  const amount = BigInt(value ?? 0);
  const digits = (amount < 0n ? -amount : amount).toString().padStart(3,"0");
  return formatPrice((amount < 0n ? "-" : "")+digits.slice(0,-2)+"."+digits.slice(-2));
}

function Fields({fields,values,setValues}) {
  const extra=field=>["bonus","allowance","deductions","recovery","replaces","kind","scheduled_minutes","overtime_percent","paid_weekly_holiday"].includes(field.key);
  const render=({key,title,options,type,decimal,optional}) => {
    const change = event => setValues({...values,[key]:type==="checkbox" ? event.target.checked : event.target.value});
    return <label key={key}><T>{title}</T>
      {options ? <select required={!optional} value={values[key]??""} onChange={change}>
        <option value=""><T>{"Choose"}</T></option>{options.map(option => {
          const [id,name] = Array.isArray(option) ? option : [option,option.replaceAll("_"," ")];
          return <option key={id} value={id}><T>{name}</T></option>;
        })}</select> : type==="checkbox" ? <input type="checkbox" checked={!!values[key]} onChange={change}/> :
        <input required={!optional} inputMode={decimal?"decimal":undefined} pattern={decimal?"[0-9]+([.][0-9]{1,2})?":undefined}
          type={type||"text"} min={type==="number"?0:undefined} value={values[key]??""} onChange={change}/>}
    </label>;
  };
  return <>{fields.filter(f=>!extra(f)).map(render)}{fields.some(extra)&&<details className="form-advanced"><summary><T>{fields.some(f=>f.key==="kind")?"Advanced employee settings":"Bonus, deductions and adjustments"}</T></summary><div className="purchase-fields">{fields.filter(extra).map(render)}</div></details>}</>;
}

export default function Payroll() {
  const employee=useOutletContext();
  const allowed=key=>employee.permissions.includes(key);
  const attendance=allowed("attendance"), payroll=allowed("payroll"), owner=allowed("employment_admin"), self=allowed("own_payslips");
  const [setup,setSetup]=useState(null), [history,setHistory]=useState(null), [daily,setDaily]=useState(null);
  const [day,setDay]=useState(""), [filter,setFilter]=useState({}), [form,setForm]=useState(null), [payslip,setPayslip]=useState(null);
  const [error,setError]=useState(""), [notice,setNotice]=useState(""), [busy,setBusy]=useState(false);
  const lock=useRef(false), operation=useRef(null);
  async function run(action) {
    if(lock.current) return;
    lock.current=true;setBusy(true);setError("");setNotice("");
    try {await action();}
    catch(failure){setError(failure.response?.data?.error?.message || "Unable to reach the local system. Please retry.");}
    finally {lock.current=false;setBusy(false);}
  }
  const params = () => Object.fromEntries(Object.entries(filter).filter(([,value])=>value));
  async function loadHistory(){if(payroll||self)setHistory((await api.get("/payroll",{params:params(),timeout:10000})).data);}
  async function loadAttendance(value){if(attendance&&value)setDaily((await api.get("/attendance",{params:{day:value},timeout:10000})).data);}
  async function load(){
    const {data}=await api.get("/employment",{timeout:10000});
    setSetup(data);
    const selected=day||data.today;
    if(!day)setDay(selected);
    await Promise.all([loadHistory(),loadAttendance(selected)]);
  }
  const initialize=useEffectEvent(()=>{if(attendance||payroll||self) run(load);});
  useEffect(()=>{initialize();},[attendance,payroll,self]);
  function open(title,path,fields,defaults={},convert=value=>value) {
    setForm({title,path,fields,values:defaults,convert});
  }
  async function submit(event){
    event.preventDefault();
    await run(async()=>{
      const {branch_id,...body}=form.convert(form.values);
      const signature=JSON.stringify([form.path,branch_id,body]);
      if(operation.current?.signature!==signature)operation.current={signature,id:crypto.randomUUID()};
      await api.post(form.path,{...body,operation_id:operation.current.id},{timeout:10000,params:branch_id ? {branch_id} : undefined});
      operation.current=null;setForm(null);setNotice("Record saved.");await load();
    });
  }
  async function download(){
    const {data}=await api.get("/payroll",{params:{...params(),export:"csv"},responseType:"blob",timeout:10000});
    const url=URL.createObjectURL(data),link=document.createElement("a");
    link.href=url;link.download="payroll.csv";link.click();setTimeout(()=>URL.revokeObjectURL(url),1000);
  }
  if(!attendance&&!payroll&&!self)return <section className="panel"><h1><T>{"Attendance and Payroll"}</T></h1><p><T>{"Access requires permission."}</T></p></section>;
  const profiles=setup?.profiles||[], accounts=setup?.accounts||[];
  const payFields=[selection("account_id","Funds account",accounts.map(item=>[item.id,item.name+" / "+item.method])),
    amount("amount","Amount (PKR)"),input("reference","Digital payment reference",{optional:true}),reason];
  const verifyFields=[selection("status","Decision",["CONFIRMED","REJECTED"]),checked("checked","I checked external evidence"),reason];
  return <div className="purchase-page">
    <section className="panel financial-controls">
      <h1><T>{"Attendance and Payroll "}</T><small lang="ur" dir="rtl">حاضری اور تنخواہ</small></h1>
      <p>{setup?.branch}</p>{busy&&<p role="status"><T>{"Working..."}</T></p>}{notice&&<p role="status"><T>{notice}</T></p>}
      {error&&<p role="alert"><T>{error}</T> <button className="secondary-btn" onClick={()=>run(load)}><T>{"Refresh"}</T></button></p>}
      {form&&<form onSubmit={submit}><fieldset className="purchase-fields" disabled={busy}>
        <legend><T>{form.title}</T></legend><Fields fields={form.fields} values={form.values} setValues={values=>setForm({...form,values})}/>
        <button className="primary-btn"><T>{"Save"}</T></button><button type="button" className="secondary-btn" onClick={()=>setForm(null)}><T>{"Cancel"}</T></button>
      </fieldset></form>}
    </section>
    {(payroll||owner)&&<details className="panel financial-controls">
      <summary><T>Employee pay and advances</T></summary><p><T>{"Employees at this branch "}</T>{profiles.length}</p>
      {owner&&<button className="primary-btn" disabled={busy} onClick={()=>open("New employment profile","/employment",[
        {...selection("login_id","Existing software login (optional)",setup.available_logins.map(item=>[item.id,item.full_name])),optional:true},
        input("name","Full name"),input("phone","Phone",{optional:true}),date("joined","Joining date"),
        input("emergency","Emergency contact",{optional:true}),input("notes","Employment notes",{optional:true}),reason
      ],{},value=>({...value,login_id:value.login_id?Number(value.login_id):null}))}><T>{"Add Employee Profile"}</T></button>}
      {profiles.map(item=><article key={item.id}>
        <h3>{item.name}<T>{" / Employee #"}</T>{item.id}</h3><p>{item.phone}<T>{" / Joined "}</T>{item.joined}<T>{" / Advance outstanding "}</T>{money(item.advance_balance)}</p>
        {item.terms?.map(term=><details key={term.id}><summary><T>{"Pay rate · "}</T>{money(term.rate)} / <T>{term.kind}</T></summary><p>{term.effective} / {term.designation} / <T>{term.status}</T> / <T>{term.kind}</T> / {money(term.rate)}</p></details>)}
        {owner&&<button className="secondary-btn" disabled={busy} onClick={()=>open("Approve employment terms","/employment/"+item.id+"/terms",[
          selection("branch_id","Employment branch",employee.branches.map(branch=>[branch.id,branch.name])),
          date("effective","Effective date"),input("designation","Designation"),selection("status","Employment status",["ACTIVE","ENDED"]),
          selection("kind","Salary type",["MONTHLY","DAILY","HOURLY"]),amount("rate","Rate (PKR)"),
          selection("preference","Payment preference",methods),number("scheduled_minutes","Scheduled minutes per day"),
          number("overtime_percent","Overtime percentage of base hourly rate"),
          checked("paid_weekly_holiday","Weekly holiday is paid"),
          checked("policy_confirmed","I approve the applicable terms, including calendar-day proration for monthly rates"),reason
        ],{kind:"MONTHLY",scheduled_minutes:480,overtime_percent:100,paid_weekly_holiday:true,status:"ACTIVE",branch_id:api.defaults.headers.common["X-Branch-Id"] || employee.branches[0]?.id},value=>({...value,policy_confirmed:!!value.policy_confirmed,paid_weekly_holiday:!!value.paid_weekly_holiday}))}><T>{"Add Effective Terms"}</T></button>}
        {owner&&<button className="secondary-btn" disabled={busy} onClick={()=>open("Issue salary advance","/employment/"+item.id+"/advances",payFields)}><T>{"Record Advance"}</T></button>}
      </article>)}
    </details>}
    {attendance&&<details className="panel financial-controls"><summary>Advanced attendance</summary><p>Fixed monthly salary does not require daily attendance. Recorded attendance still applies.</p>
      <h2><T>{"Daily Attendance "}</T><small lang="ur" dir="rtl">روزانہ حاضری</small></h2>
      <label><T>{"Date (Pakistan)"}</T><input type="date" value={day} onChange={event=>{setDay(event.target.value);setDaily(null);run(()=>loadAttendance(event.target.value));}}/></label>
      {daily&&<p><T>{"Employees "}</T>{daily.length}<T>{" / Approved "}</T>{daily.filter(item=>item.attendance?.approved).length}<T>{" / Missing "}</T>{daily.filter(item=>!item.attendance).length}
        {Object.entries(daily.reduce((counts,item)=>{
          const state=item.attendance?.status;
          if(state) counts[state]=(counts[state]||0)+1;
          return counts;
        },{})).map(([state,count])=><span key={state}> / <T>{state.replaceAll("_"," ")}</T> {count}</span>)}</p>}
      {daily?.map(item=><p key={item.id}>{item.name} / <T>{item.attendance?.status||"Missing"}</T> <T>{item.attendance?.approved?" / Approved":""}</T>{" "}
        <button className="secondary-btn" disabled={busy} onClick={()=>open("Record or correct attendance","/attendance",[
          selection("status","Attendance",["PRESENT","ABSENT","HALF_DAY","PAID_LEAVE","UNPAID_LEAVE","WEEKLY_HOLIDAY"]),
          number("minutes","Regular minutes"),number("overtime","Overtime minutes"),checked("approved","Approve this attendance"),reason
        ],{status:item.attendance?.status||"PRESENT",minutes:item.attendance?.minutes||0,overtime:item.attendance?.overtime||0},
        value=>({...value,profile_id:item.id,day,approved:!!value.approved}))}><T>{"Record Attendance"}</T></button>
      </p>)}
    </details>}
    {(payroll||self)&&<section className="panel financial-controls">
      <h2><T>{"Salary History and Payslips "}</T><small lang="ur" dir="rtl">تنخواہ کی تفصیل</small></h2>
      <form onSubmit={event=>{event.preventDefault();run(loadHistory);}}><fieldset className="purchase-fields" disabled={busy}>
        <Fields fields={[{...date("start","From"),optional:true},{...date("end","Through"),optional:true},
          ...(payroll?[{...selection("profile_id","Employee",profiles.map(item=>[item.id,item.name])),optional:true}]:[])]} values={filter} setValues={setFilter}/>
        <button className="secondary-btn"><T>{"Apply Filters"}</T></button>
      </fieldset></form>
      {payroll&&<>
        <dl className="closing-summary">
          <div><dt><T>{"Salary expense"}</T></dt><dd><T>{history?.salary_expense==null?"—":money(history.salary_expense)}</T></dd></div>
          <div><dt><T>{"Approved earnings"}</T></dt><dd><T>{history?.approved_total==null?"—":money(history.approved_total)}</T></dd></div>
          <div><dt><T>{"Salary paid"}</T></dt><dd><T>{history?.paid_total==null?"—":money(history.paid_total)}</T></dd></div>
          <div><dt><T>{"Remaining salary"}</T></dt><dd><T>{history?.outstanding_total==null?"—":money(history.outstanding_total)}</T></dd></div>
        </dl>
        <p><T>{"Pending approvals "}</T>{history?.runs.filter(r=>r.state==="PENDING_APPROVAL").length??"—"}</p>
        <button className="primary-btn" disabled={busy} onClick={()=>open("Calculate payroll draft","/payroll",[
          selection("profile_id","Employee",profiles.map(item=>[item.id,item.name])),date("start","First day"),date("end","Last day"),
          amount("bonus","Bonus (PKR)"),amount("allowance","Allowance (PKR)"),amount("deductions","Authorized deductions (PKR)"),
          amount("recovery","Advance recovery (PKR)"),{...number("replaces","Reversed payroll ID (optional)"),optional:true},reason
        ],{bonus:"0",allowance:"0",deductions:"0",recovery:"0"},value=>({...value,replaces:value.replaces?Number(value.replaces):null}))}><T>{"New Payroll Draft"}</T></button>{" "}
        <button className="secondary-btn" disabled={busy} onClick={()=>run(download)}><T>{"Export CSV"}</T></button>
      </>}
      {history?.runs.map(item=><details className="pay-run" key={item.id}>
        <summary>{item.name} · {item.start_day} – {item.end_day}<T>{" · Remaining salary "}</T>{money(item.outstanding)} · <T>{item.state.replaceAll("_"," ")}</T></summary>
        <h3>{item.name} / #{item.id} / <T>{item.state.replaceAll("_"," ")}</T></h3><p>{item.start_day}<T>{" through "}</T>{item.end_day}<T>{" / Net "}</T>{money(item.net)}<T>{" / Outstanding "}</T>{money(item.outstanding)}</p>
        <button className="secondary-btn" onClick={()=>setPayslip(item)}><T>{"View Payslip"}</T></button>{" "}
        {payroll&&item.state==="DRAFT"&&<button className="secondary-btn" disabled={busy} onClick={()=>open("Submit payroll","/payroll/"+item.id+"/transition",[reason],{action:"SUBMIT"})}><T>{"Submit Draft"}</T></button>}
        {owner&&item.state==="PENDING_APPROVAL"&&<button className="secondary-btn" disabled={busy} onClick={()=>open("Approve payroll","/payroll/"+item.id+"/transition",[reason],{action:"APPROVE"})}><T>{"Approve Payroll"}</T></button>}
        {owner&&["DRAFT","PENDING_APPROVAL","APPROVED"].includes(item.state)&&!item.paid&&!item.pending&&<button className="secondary-btn" disabled={busy}
          onClick={()=>open("Reverse or cancel payroll","/payroll/"+item.id+"/transition",[reason],{action:"REVERSE"})}><T>{"Reverse or Cancel"}</T></button>}
        {payroll&&item.outstanding>item.pending&&<button className="secondary-btn" disabled={busy}
          onClick={()=>open("Record salary payment","/payroll/"+item.id+"/payments",payFields)}><T>{"Record Payment"}</T></button>}
        {payroll&&item.payments.filter(payment=>payment.status==="PENDING").map(payment=><button className="secondary-btn" key={payment.id} disabled={busy}
          onClick={()=>open("Verify salary payment","/payroll/payments/"+payment.id+"/decision",verifyFields)}><T>{"Verify Payment #"}</T>{payment.id}</button>)}
      </details>)}
      {payroll&&<><h3><T>{"Advance history"}</T></h3>{history?.advances.map(item=><p key={item.id}>{item.name} / {money(item.amount)} / <T>{item.status}</T> / {item.account}{" "}
        {item.status==="PENDING"&&<button className="secondary-btn" disabled={busy} onClick={()=>open("Verify advance","/payroll/payments/"+item.id+"/decision",verifyFields)}><T>{"Verify Advance"}</T></button>}
      </p>)}</>}
    </section>}
    {payslip&&<section className="panel financial-document">
      <h2>{business.name}<T>{" / Payslip #"}</T>{payslip.id}</h2><p>{payslip.name} / {setup?.branch} / {payslip.start_day}<T>{" through "}</T>{payslip.end_day} / <T>{payslip.state}</T></p>
      <dl>{Object.entries({basic:"Basic earnings",overtime:"Overtime",bonus:"Bonus",allowance:"Allowance",gross:"Gross salary",
        deductions:"Deductions",recovery:"Advance recovery",net:"Net salary",paid:"Confirmed paid",outstanding:"Outstanding"}).map(([key,title])=>
        <div key={key}><dt><T>{title}</T></dt><dd>{money(payslip[key])}</dd></div>)}</dl>
      <ul>{payslip.payments.map(item=><li key={item.id}>{item.created_at}<T>{" UTC / "}</T>{item.account} / {money(item.amount)} / <T>{item.status}</T></li>)}</ul>
      <div className="financial-controls"><button className="secondary-btn" onClick={()=>window.print()}><T>{"Print Payslip"}</T></button>{" "}
        <button className="secondary-btn" onClick={()=>setPayslip(null)}><T>{"Close"}</T></button></div>
    </section>}
  </div>;
}
