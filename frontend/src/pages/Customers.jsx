// text-localized
import {T} from "../ui/Language";
import {useEffectEvent,useEffect,useRef,useState} from "react";
import {useLocation,useOutletContext} from "react-router-dom";
import api from "../services/api";
import {business} from "../business";
import {formatPrice} from "./inventoryPresentation";
import {methods} from "./PaymentFields";
import "./Purchases.css";
import "./FinancialReports.css";

const money = amount => formatPrice((Number(amount ?? 0) / 100).toFixed(2));
const pkr = amount => (Number(amount ?? 0) / 100).toFixed(2);
const title = value => value?.replaceAll("_"," ");
const statuses = [["ACTIVE","Active"],["CREDIT_BLOCKED","Credit blocked"],["ARCHIVED","Archived"]];
const ages = [["not_due","Not yet due"],["days_1_30","1–30 days"],["days_31_60","31–60 days"],
  ["days_61_90","61–90 days"],["over_90","Over 90 days"]];
const reason = {name:"reason",label:"Reason / وجہ"};
const field = (name,label,options={}) => ({name,label,...options});
const params = values => Object.fromEntries(Object.entries(values).filter(([,value])=>value!==""));
const datePK = () => new Intl.DateTimeFormat("en-CA",{timeZone:"Asia/Karachi"}).format(new Date());

export default function Customers(){
  const employee = useOutletContext();
  const manager = employee.permissions.includes("credit_manage");
  const cashier = employee.permissions.includes("pos");
  const owner = employee.role==="OWNER";
  const verifier = manager && employee.permissions.includes("verify_payments");
  const review = useLocation().state;
  const overdue = manager && review?.attention === "overdue";
  const [filters,setFilters] = useState({customer:"",start:"",end:overdue ? review.end : "",overdue:overdue ? "true" : "",consolidated:""});
  const [dashboard,setDashboard] = useState(null);
  const [customers,setCustomers] = useState([]);
  const [accounts,setAccounts] = useState([]);
  const [statement,setStatement] = useState(null);
  const [form,setForm] = useState(null);
  const [busy,setBusy] = useState(false);
  const [error,setError] = useState("");
  const [notice,setNotice] = useState("");
  const locked = useRef(false);
  const attempt = useRef(null);
  const customer = customers.find(item=>String(item.id)===String(filters.customer));
  const profile = dashboard?.customers.find(item=>item.id===customer?.id);
  const pendingHeading = useRef(null);
  useEffect(() => {
    if (review?.attention === "repayments" && dashboard) pendingHeading.current?.focus();
  }, [review, dashboard]);

  async function load(query=filters){
    const statementParams=params({start:query.start,end:query.end});
    const [list,view,detail] = await Promise.all([
      api.get("/udhaar/options",{params:{for_repayment:true}}),
      manager ? api.get("/udhaar",{params:params(query)}) : null,
      query.customer ? api.get(`/udhaar/customers/${query.customer}/statement`,{params:statementParams}) : null,
    ]);
    setCustomers(list.data);
    setDashboard(view?.data ?? null);
    setStatement(detail?.data ?? null);
  }

  async function work(action){
    if(locked.current)return;
    locked.current=true;
    setBusy(true);
    setError("");
    setNotice("");
    try {await action();}
    catch(failure){setError(failure.response?.data?.error?.message || failure.message || "Check the local connection.");}
    finally {locked.current=false;setBusy(false);}
  }

  const initialize=useEffectEvent(()=>{
    if(manager||cashier){
      work(async()=>{
        const [,result]=await Promise.all([load(),api.get("/payments/accounts")]);
        setAccounts(result.data);
      });
    }
  });
  useEffect(()=>{initialize();},[manager,cashier]);

  function open(label,path,fields,values={},convert=value=>value){
    attempt.current=null;
    setError("");
    setForm({label,path,fields,values,convert});
  }

  function edit(item){
    open(item?"Edit customer":"New customer",`/udhaar/customers${item?"/"+item.id:""}`,[
      field("name","Full name / نام"),field("phone","Contact number / فون"),
      field("address","Address", {optional:true}),field("notes","Notes",{optional:true}),
      field("credit_limit","Credit limit (PKR)"),field("terms_days","Payment terms (days)",{type:"number",min:0,max:365}),
      field("status","Account status",{options:statuses}),reason
    ],item?{name:item.name,phone:item.phone,address:item.address,notes:item.notes,credit_limit:pkr(item.credit_limit),
      terms_days:item.terms_days,status:item.status}:{status:"ACTIVE",credit_limit:"0.00",terms_days:30},
    value=>({...value,terms_days:Number(value.terms_days)}));
  }

  function openBalance(){
    open("Verified opening balance",`/udhaar/customers/${customer.id}/opening`,[
      field("amount","Amount (PKR)"),field("effective_date","Effective date",{type:"date"}),
      field("due_date","Due date",{type:"date"}),field("already_booked","Assign an existing receivables opening",{type:"checkbox"}),reason
    ],{effective_date:datePK(),due_date:datePK()});
  }

  function repay(){
    open("Record repayment / ادھار کی وصولی",`/udhaar/customers/${customer.id}/repayments`,[
      field("account_id","Receiving account",{options:accounts.map(item=>[item.id,`${methods[item.method]} / ${item.name}`])}),
      field("amount","Amount received (PKR)"),
      field("reference","Digital transaction reference",{digital:true}),
      field("invoice_ids","Invoice allocation",{multiple:true,options:statement.invoices.map(item=>[
        item.id,`${item.reference||"Opening balance #"+item.id} / ${money(item.remaining)}`
      ])}),
      ...(manager?[field("allow_deposit","Approve excess as a customer deposit",{type:"checkbox"})]:[]),reason
    ],{invoice_ids:[]},value=>{
      const account=accounts.find(item=>item.id===Number(value.account_id));
      return {payment:{account_id:account.id,method:account.method,amount:value.amount,
        ...(account.method==="CASH"?{cash_received:value.amount}:{transaction_reference:value.reference})},
      invoice_ids:value.invoice_ids.map(Number),allow_deposit:!!value.allow_deposit,reason:value.reason};
    });
  }

  async function submit(event){
    event.preventDefault();
    await work(async()=>{
      const values=form.convert(form.values);
      const signature=JSON.stringify([form.path,values]);
      if(attempt.current?.signature!==signature)attempt.current={signature,id:crypto.randomUUID()};
      const response=await api.post(form.path,{...values,operation_id:attempt.current.id},{timeout:15000});
      setForm(null);
      attempt.current=null;
      const query=form.path==="/udhaar/customers"?{...filters,customer:String(response.data.id)}:filters;
      setFilters(query);
      await load(query);
      setNotice("Record saved.");
    });
  }

  async function exportStatement(){
    const result=await api.get(`/udhaar/customers/${customer.id}/statement`,{
      params:{...params({start:filters.start,end:filters.end}),export:"csv"},responseType:"blob"
    });
    const url=URL.createObjectURL(result.data);
    const link=document.createElement("a");
    link.href=url;
    link.download=`udhaar-${customer.id}.csv`;
    link.click();
    setTimeout(()=>URL.revokeObjectURL(url),1000);
  }

  function choose(value){
    const query={...filters,customer:String(value)};
    setFilters(query);
    setForm(null);
    work(()=>load(query));
  }

  if(!manager&&!cashier)return <section className="panel"><h1><T>{"Customers / ادھار"}</T></h1><p><T>{"Access requires permission."}</T></p></section>;

  const summary=dashboard?.totals;
  const reminder=statement ? `${business.name} — ${statement.customer.name}, your outstanding balance as of ${statement.through} is ${money(statement.balance)}. Please contact the shop to arrange payment.` : "";

  return <div className="purchase-page">
    <section className="panel financial-controls">
      <h1><T>Udhaar</T></h1>
      {error&&<p role="alert"><T>{error}</T></p>}{notice&&<p role="status"><T>{notice}</T></p>}{busy&&<p role="status"><T>{"Working..."}</T></p>}
      <form onSubmit={event=>{event.preventDefault();work(()=>load());}}>
        <fieldset className="purchase-fields" disabled={busy}>
          <label><T>{"Customer / گاہک"}</T><select value={filters.customer} onChange={event=>choose(event.target.value)}>
            <option value=""><T>{manager?"All branch customers":"Choose a customer"}</T></option>
            {customers.map(item=><option key={item.id} value={item.id}>{item.name} / {item.phone}</option>)}
          </select></label>
          <details className="more-filters" open={!!(filters.start||filters.end||filters.overdue||filters.consolidated)||undefined}><summary><T>Dates and more choices</T></summary><div>
          {["start","end"].map((key,index)=><label key={key}><T>{index?"Through":"From"}</T>
            <input type="date" value={filters[key]} onChange={event=>setFilters({...filters,[key]:event.target.value})}/>
          </label>)}
          {manager&&<label><T>{"Overdue status"}</T><select value={filters.overdue} onChange={event=>setFilters({...filters,overdue:event.target.value})}>
            <option value=""><T>{"All"}</T></option><option value="true"><T>{"Overdue"}</T></option><option value="false"><T>{"No overdue balance"}</T></option>
          </select></label>}
          {manager&&<label><T>{"Branch scope"}</T><select value={filters.consolidated} onChange={event=>setFilters({...filters,consolidated:event.target.value})}>
            <option value=""><T>{"Current branch"}</T></option><option value="true"><T>{"Assigned branches"}</T></option>
          </select></label>}
          <button className="secondary-btn"><T>{"Apply Filters"}</T></button>
          </div></details>
        </fieldset>
      </form>
      <div className="financial-buttons">
        {manager&&<button className="primary-btn" disabled={busy} onClick={()=>edit(null)}><T>{"New Customer"}</T></button>}
        {profile&&<button className="secondary-btn" disabled={busy} onClick={()=>edit(profile)}><T>{"Edit Customer"}</T></button>}
        {owner&&customer&&<button className="secondary-btn" disabled={busy} onClick={openBalance}><T>{"Opening Balance"}</T></button>}
        {customer&&statement&&<>
          <button className="primary-btn" disabled={busy} onClick={repay}><T>{"Receive Payment"}</T></button>
          <button className="secondary-btn" onClick={()=>window.print()}><T>{"Print Statement"}</T></button>
          {manager&&<button className="secondary-btn" disabled={busy} onClick={()=>work(exportStatement)}><T>{"Export CSV"}</T></button>}
        </>}
      </div>
      {form&&<form onSubmit={submit}>
        <fieldset className="purchase-fields" disabled={busy}><legend><T>{form.label}</T></legend>
          {form.fields.map(item=>{
            const value=form.values[item.name]??(item.multiple?[]:"");
            const change=event=>setForm({...form,values:{...form.values,[item.name]:
              item.multiple?Array.from(event.target.selectedOptions,option=>option.value):
                item.type==="checkbox"?event.target.checked:event.target.value}});
            if(item.digital && !accounts.some(account=>account.id===Number(form.values.account_id)&&account.method!=="CASH"))return null;
            return <label key={item.name}><T>{item.label}</T>
              {item.options?<select value={value} multiple={item.multiple} required={!item.multiple} onChange={change}>
                {!item.multiple&&<option value=""><T>{"Choose"}</T></option>}
                {item.options.map(([id,name])=><option key={id} value={id}><T>{name}</T></option>)}
              </select>:item.type==="checkbox"?<input type="checkbox" checked={!!value} onChange={change}/>:
                <input type={item.type||"text"} min={item.min} max={item.max} required={!item.optional} value={value} onChange={change}/>}
            </label>;
          })}
          <button className="primary-btn"><T>{"Save"}</T></button>
          <button type="button" className="secondary-btn" onClick={()=>setForm(null)}><T>{"Cancel"}</T></button>
        </fieldset>
      </form>}
    </section>
    {summary&&<section className="panel financial-controls">
      <h2>{dashboard.branch}<T>{" / Credit dashboard"}</T></h2>
      <dl className="closing-summary">{[["receivable","Remaining balance"],["collections_period","Amount received"],["overdue","Overdue balance"]].map(([key,label])=><div key={key}><dt><T>{label}</T></dt><dd>{money(summary[key])}</dd></div>)}</dl>
      <details><summary><T>Detailed figures</T></summary>
      <dl className="financial-cards">
        {[["receivable","Receivables"],["credit_today","Credit sales today"],["credit_month","Credit sales this month"],
          ["collections_today","Collections today"],["collections_month","Collections this month"],
          ["credit_period","Credit sales in range"],["collections_period","Collections in range"],["overdue","Overdue balance"]].map(([key,label])=>
          <div key={key}><dt><T>{label}</T></dt><dd>{money(summary[key])}</dd></div>)}
        {[["outstanding_customers","Outstanding customers"],["over_limit","Over credit limit"],["pending","Pending digital repayments"]].map(([key,label])=>
          <div key={key}><dt><T>{label}</T></dt><dd>{summary[key]}</dd></div>)}
      </dl>
      </details>
      {dashboard.branches&&<div className="purchase-table"><table>
        <thead><tr><th><T>{"Branch"}</T></th><th><T>{"Receivables"}</T></th><th><T>{"Overdue"}</T></th><th><T>{"Pending digital repayments"}</T></th></tr></thead>
        <tbody>{dashboard.branches.map(item=><tr key={item.name}>
          <th>{item.name}</th><td>{money(item.receivable)}</td><td>{money(item.overdue)}</td><td>{item.pending}</td>
        </tr>)}</tbody>
      </table></div>}
      <ul className="simple-list udhaar-list">{dashboard.customers.map(item=><li key={item.id}><button type="button" disabled={busy} onClick={()=>{choose(item.id);window.scrollTo({top:0});}}>
        <span className="staff-letter" aria-hidden="true">{item.name.slice(0,1).toUpperCase()}</span>
        <span><b>{item.name}</b><small><T>{"View balance / Receive payment"}</T></small>{item.status!=="ACTIVE"&&<mark>{title(item.status)}</mark>}</span>
        <span className="item-price"><b>{money(item.balance)}</b></span></button></li>)}</ul>
      <details><summary><T>{"Credit limits and overdue details"}</T></summary>
      <div className="purchase-table"><table><thead><tr><th><T>{"Customer"}</T></th><th><T>{"Status"}</T></th><th><T>{"Balance"}</T></th><th><T>{"Limit"}</T></th>
        {ages.map(([key,label])=><th key={key}><T>{label}</T></th>)}</tr></thead>
        <tbody>{dashboard.customers.map(item=><tr key={item.id}>
          <th><button className="secondary-btn" disabled={busy} onClick={()=>choose(item.id)}>{item.name}</button></th>
          <td>{title(item.status)}</td><td>{money(item.balance)}</td>
          <td>{money(item.credit_limit)} <T>{item.over_limit?"Over limit":item.near_limit?"Near limit":""}</T></td>
          {ages.map(([key])=><td key={key}>{money(item.aging[key])}</td>)}
        </tr>)}</tbody></table></div></details>
      {review?.attention === "repayments" && <h3 tabIndex={-1} ref={pendingHeading}><T>{"Pending digital repayments ("}</T>{dashboard.pending.length})</h3>}
      {dashboard.pending.map(item=><article key={item.id}>
        <p><T>{"Digital repayment #"}</T>{item.id} / {customers.find(profile=>profile.id===item.customer_id)?.name} / {money(item.amount)} / {item.reference}</p>
        {verifier&&["CONFIRMED","REJECTED"].map(decision=><button key={decision} className="secondary-btn" disabled={busy} onClick={()=>
          open(decision==="CONFIRMED"?"Confirm repayment against receiving account":"Reject repayment",
            `/udhaar/repayments/${item.id}/decision`,[reason],{decision})}><T>{decision==="CONFIRMED"?"Verify receipt":"Reject claim"}</T></button>)}
      </article>)}
    </section>}
    {statement&&<section className="panel financial-document chakki-register">
      <h2><T>{"Customer statement "}</T><small lang="ur" dir="rtl">گاہک کا کھاتہ</small></h2>
      <p>{business.name} / {statement.branch} / #{statement.customer.id} {statement.customer.name} / {statement.customer.phone}</p>
      <p><T>{"Previous balance / پچھلا بقایا "}</T><strong>{money(statement.previous)}</strong></p>
      <p><T>{"Outstanding through "}</T>{statement.through} / بقایا <strong>{money(statement.balance)}</strong><T>{" / Deposits "}</T>{money(statement.deposits)}</p>
      <div className="purchase-table"><table><thead><tr><th><T>{"Date / تاریخ"}</T></th><th><T>{"Transaction / لین دین"}</T></th><th><T>{"Invoice / رسید"}</T></th>
        <th><T>{"Due date / مقررہ تاریخ"}</T></th><th><T>{"Amount / رقم"}</T></th><th><T>{"Balance / بقایا"}</T></th>{owner&&<th className="financial-controls"><T>{"Actions"}</T></th>}</tr></thead>
        <tbody>{statement.entries.map(item=><tr key={item.id}>
          <td>{item.business_date}</td><td>{title(item.kind)}</td><td>{item.invoice_reference||"Opening #"+(item.invoice_id||item.id)}</td>
          <td>{item.due_date||"—"}</td><td>{money(item.amount)}</td><td>{money(item.balance)}</td>
          {owner&&<td className="financial-controls">
            {statement.invoices.some(invoice=>invoice.id===item.id)&&<button className="secondary-btn" disabled={busy} onClick={()=>
              open("Adjust invoice balance",`/udhaar/invoices/${item.id}/adjust`,[
                field("kind","Adjustment",{options:[["CREDIT_NOTE","Credit note"],["CORRECTION","Correction"],["WRITE_OFF","Write-off"]]}),
                field("amount","Amount (PKR)"),reason
              ])}><T>{"Adjust"}</T></button>}
            {item.kind==="REPAYMENT"&&<button className="secondary-btn" disabled={busy} onClick={()=>
              open("Refund a confirmed repayment",`/udhaar/entries/${item.id}/refund`,[
                field("amount","Refund amount (PKR)"),field("transfer_reference","Outgoing reference (for digital payment)",{optional:true}),reason
              ])}><T>{"Refund"}</T></button>}
          </td>}
        </tr>)}</tbody></table></div>
      {statement.receipts.length>0&&<details className="financial-controls"><summary><T>{"Repayment receipts"}</T></summary>
        <ul>{statement.receipts.map(item=><li key={item.id}>#{item.id} / <T>{methods[item.method]}</T> / {money(item.amount)} /
          {" "}{title(item.status)} {item.deposit>0&&`/ Deposit ${money(item.deposit)}`}</li>)}</ul>
      </details>}
      {statement.balance>0&&<details className="financial-controls"><summary><T>{"Payment reminder / ادائیگی یاد دہانی"}</T></summary>
        <p>{reminder}</p><button className="secondary-btn" onClick={()=>work(async()=>{
          await navigator.clipboard.writeText(reminder);
          setNotice("Reminder copied.");
        })}><T>{"Copy Reminder"}</T></button>
      </details>}
    </section>}
  </div>;
}
