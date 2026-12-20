// text-localized
import {T} from "../ui/Language";
import { useEffect, useRef, useState } from "react";
import { useLocation, useOutletContext } from "react-router-dom";
import { matchesTransfer } from "./attentionModel";
import api from "../services/api";
import "./Purchases.css";
import "./BranchTransfers.css";

const states = ["DRAFT","PENDING_APPROVAL","APPROVED","DISPATCHED","PARTIALLY_RECEIVED","RECEIVED","DISPUTED","CANCELLED","OVERDUE"];
const methods = {CASH:"Cash", JAZZCASH:"JazzCash", EASYPAISA:"EasyPaisa", BANK_TRANSFER:"Bank transfer"};
const actionLabels = {SUBMIT:"Submit for approval",APPROVE:"Approve",CANCEL:"Cancel transfer",DISPATCH:"Dispatch",RECEIVE:"Confirm receipt",
  DISPUTE:"Report discrepancy",LOSS:"Approve loss",RETURN:"Authorize return",RESTOCK:"Confirm returned stock or funds",RESOLVE:"Close discrepancy observation"};
const pretty = value => value.toLowerCase().replaceAll("_"," ").replace(/^./,letter => letter.toUpperCase());
const qty = value => (Number(value || 0) / 1000).toFixed(3).replace(/\.?0+$/," ").trim();
const money = value => {
  const digits = String(value || "0").padStart(3,"0");
  return `PKR ${digits.slice(0,-2)}.${digits.slice(-2)}`;
};
const emptyLine = () => ({product_id:"",quantity:"",unit:""});
const filterFields = {branch_filter:"",status:"",product:"",employee:"",start:"",end:""};
const draftFields = () => ({kind:"STOCK",destination:"",due:"",reason:"",transport:"",notes:"",lines:[emptyLine()],
  amount:"",source_account:"",destination_method:"",independent:false});

function TransferDocument({transfer}) {
  return <section className="panel transfer-print" aria-label="Transfer slips">
    <h2><T>{"Transfer dispatch and receipts / روانگی اور وصولی"}</T></h2>
    <p><strong>{transfer.source} → {transfer.destination}</strong> · <T>{pretty(transfer.state)}</T> · <code>{transfer.id}</code></p>
    {transfer.events.map(event => <article key={event.event_id} className="transfer-event">
      <h3><T>{pretty(event.action)}</T> · {event.created_at}<T>{" UTC"}</T></h3>
      <p>{event.employee || "Branch system"} · {event.reason}</p>
      {event.detail.transport && <p><T>{"Transport: "}</T>{event.detail.transport}</p>}
      {event.detail.notes && <p>{event.detail.notes}</p>}
      {event.detail.reference && <p><T>{"Reference: "}</T>{event.detail.reference}</p>}
      {event.detail.transport_expense && <p><T>{"Linked transport expense #"}</T>{event.detail.transport_expense}</p>}
      {event.data.kind === "FUNDS" && event.data.funds !== "0" && <p>{money(event.data.funds)} <T>{event.data.discrepancy !== "0" ? `· discrepancy ${money(event.data.discrepancy)}` : ""}</T></p>}
      {event.data.lines.length > 0 && <div className="purchase-table"><table>
        <thead><tr><th><T>{"Product"}</T></th><th><T>{"Quantity"}</T></th><th><T>{"Carrying value"}</T></th><th><T>{"Missing"}</T></th><th><T>{"Damaged"}</T></th><th><T>{"Incorrect"}</T></th></tr></thead>
        <tbody>{event.data.lines.map(line => <tr key={line.product}>
          <th scope="row"><T>{line.label}</T></th><td>{qty(line.quantity)} {line.unit}</td><td>{money(line.paisa)}</td>
          <td>{qty(line.missing)}</td><td>{qty(line.damaged)}</td><td>{qty(line.incorrect)}</td>
        </tr>)}</tbody>
      </table></div>}
    </article>)}
  </section>;
}

export default function BranchTransfers() {
  const employee = useOutletContext();
  const canDispatch = employee.permissions.includes("transfer_dispatch");
  const canReceive = employee.permissions.includes("transfer_receive");
  const owner = employee.role === "OWNER";
  const review = useLocation().state;
  const scoped = owner && employee.branches.some(b => b.branch_code === review?.branchCode && b.id === employee.activeBranchId);
  const [group,setGroup] = useState(scoped && ["pending","issues"].includes(review.attention) ? review.attention : "");
  const [filters,setFilters] = useState({...filterFields,branch_filter:scoped ? review.branchCode : ""});
  const [applied,setApplied] = useState(filters);
  const [refresh,setRefresh] = useState(0);
  const [data,setData] = useState(null);
  const [form,setForm] = useState(null);
  const [selected,setSelected] = useState(null);
  const [error,setError] = useState("");
  const [notice,setNotice] = useState("");
  const [busy,setBusy] = useState(false);
  const attempts = useRef(null);
  const visible = data?.items.filter(item => matchesTransfer(item,group)) ?? [];
  const transfer = visible.find(item => item.id === selected);
  const dispatch = transfer?.events.find(event => event.action === "DISPATCH");
  const params = Object.fromEntries(Object.entries(applied).filter(([,value]) => value));

  useEffect(() => {
    if (!canDispatch && !canReceive) return;
    const controller = new AbortController();
    api.get("/branch-transfers",{params:Object.fromEntries(Object.entries(applied).filter(([,value]) => value)),signal:controller.signal})
      .then(response => { if (!controller.signal.aborted) setData(response.data); })
      .catch(failure => { if (!controller.signal.aborted) setError(failure.response?.data?.error?.message || "Transfers are unavailable."); });
    return () => controller.abort();
  },[canDispatch,canReceive,applied,refresh]);

  function open(mode, fields) {
    attempts.current = null;
    setError(""); setNotice(""); setForm({mode,...fields});
  }
  function update(name,value) { setForm(current => ({...current,[name]:value})); }
  function editLine(index,name,value) {
    setForm(current => ({...current,lines:current.lines.map((line,position) => position!==index ? line : {
      ...line,[name]:value,...(name==="product_id" && {unit:data.products.find(item => String(item.product_id)===value)?.unit || ""})
    })}));
  }
  function doAction(action) {
    open("action",{action,reason:"",lines:dispatch?.data.lines.map(line => ({product:line.product,label:line.label,unit:line.unit,
      quantity:"",missing:"",damaged:"",incorrect:""})) || [],amount:"",discrepancy:"",confirmed:false,reference:"",
      destination_account:"",return_event:"",transport_expense:""});
  }
  async function submit(event) {
    event.preventDefault();
    if (busy || !form) return;
    let endpoint="/branch-transfers";
    let values={reason:form.reason};
    if (form.mode === "draft") {
      values={...values,kind:form.kind,destination:form.destination,due:form.due || null,independent:form.independent,
        transport:form.transport,notes:form.notes,lines:form.kind === "STOCK" ? form.lines.map(line => ({...line,product_id:Number(line.product_id)})) : [],
        amount:form.amount || "0",source_account:form.source_account ? Number(form.source_account) : null,destination_method:form.destination_method || null};
    } else if (form.mode === "observation") {
      endpoint += "/observations";
      values={...values,transfer_id:form.transfer_id,detail:form.detail};
    } else if (form.mode === "pair") {
      endpoint += `/${selected}/pair`;
      values={...values,product:form.product,local_product:Number(form.local_product)};
    } else {
      endpoint += `/${selected}/actions`;
      const claims = ["RECEIVE","DISPUTE","LOSS","RETURN"].includes(form.action) && transfer.kind === "STOCK";
      values={...values,action:form.action,confirmed:form.confirmed,reference:form.reference || null,amount:form.amount || "0",
        discrepancy:form.discrepancy || "0",destination_account:form.destination_account ? Number(form.destination_account) : null,
        return_event:form.return_event || null,transport_expense:form.transport_expense ? Number(form.transport_expense) : null,
        lines:claims ? form.lines.filter(line => ["quantity","missing","damaged","incorrect"].some(key => Number(line[key])>0))
          .map(line => ({...Object.fromEntries(Object.entries(line).filter(([key])=>key!=="label")),quantity:line.quantity || "0",missing:line.missing || "0",damaged:line.damaged || "0",incorrect:line.incorrect || "0"})) : []};
    }
    const signature=JSON.stringify([endpoint,values]);
    if (attempts.current?.signature!==signature) attempts.current={signature,key:crypto.randomUUID()};
    setBusy(true); setError(""); setNotice("");
    try {
      const response=await api.post(endpoint,{...values,operation_id:attempts.current.key});
      if (form.mode === "draft") setSelected(response.data.id);
      setNotice(form.mode === "observation" ? "Observation saved. No stock or funds were posted." : "Saved.");
      setForm(null); setRefresh(value => value+1);
    } catch (failure) { setError(failure.response?.data?.error?.message || "The transfer could not be saved. You can retry the same operation."); }
    finally { setBusy(false); }
  }
  async function exportCsv() {
    setError("");
    try {
      const response=await api.get("/branch-transfers",{params:{...params,export:"csv"},responseType:"blob"});
      const url=URL.createObjectURL(response.data);
      const link=document.createElement("a"); link.href=url; link.download="branch-transfers.csv"; link.click();
      setTimeout(() => URL.revokeObjectURL(url),1000);
    } catch { setError("The transfer CSV could not be downloaded."); }
  }

  const sourceActions=transfer?.source===data?.branch && canDispatch && transfer ? {
    DRAFT:["SUBMIT",...(owner?["CANCEL"]:[])], PENDING_APPROVAL:owner?["APPROVE","CANCEL"]:[],
    APPROVED:["DISPATCH",...(owner?["CANCEL"]:[])], DISPUTED:owner && transfer.events.some(e => e.action==="RETURN" &&
      !transfer.events.some(s => s.action==="RESTOCK" && s.data.reference===e.event_id)) ? ["RESTOCK"] : []
  }[transfer.state] || [] : [];
  const inbound=transfer?.destination===data?.branch && canReceive && dispatch && !["RECEIVED","CANCELLED"].includes(transfer.state);
  const hasOutstanding=transfer && (Number(transfer.remaining_funds)>0 || Object.values(transfer.remaining).some(value => value>0));
  const receiptActions=inbound ? (hasOutstanding ? ["RECEIVE","DISPUTE",...(owner && transfer.state==="DISPUTED"?["LOSS","RETURN"]:[])] :
    (owner && transfer.state==="DISPUTED" ? ["RESOLVE"] : [])) : [];
  const fundsOptions=data?.accounts || [];
  const claimAction=form?.mode==="action" && ["RECEIVE","DISPUTE","LOSS","RETURN"].includes(form.action);
  const showConfirmation=form?.mode==="action" && transfer?.kind==="FUNDS" && ["DISPATCH","RECEIVE","RESTOCK"].includes(form.action);

  if (!canDispatch && !canReceive) return <section className="panel"><h1><T>{"Branch Transfers"}</T></h1><p><T>{"This page requires a transfer permission."}</T></p></section>;
  return <div className="purchase-page branch-transfers">
    <section className="panel transfer-controls">
      <h1><T>{"Branch Transfers "}</T><small lang="ur" dir="rtl">برانچ منتقلی</small></h1>
      {group && <p><T>{group === "issues" ? "Disputed or overdue transfers" : "Awaiting approval, receipt or stock dispatch"}</T> · <button type="button" className="secondary-btn" onClick={() => setGroup("")}><T>{"Show all statuses"}</T></button></p>}
      <form onSubmit={event => {event.preventDefault(); setGroup(""); setApplied({...filters});}}><fieldset className="purchase-fields">
        <label><T>{"Branch filter"}</T><select value={filters.branch_filter} onChange={e => setFilters({...filters,branch_filter:e.target.value})}>
          <option value=""><T>{"Authorized branches"}</T></option>{(owner ? employee.branches : employee.branches.filter(item => item.branch_code===data?.branch)).map(item =>
            <option key={item.id} value={item.branch_code}>{item.name}</option>)}
        </select></label>
        <label><T>{"Status"}</T><select value={filters.status} onChange={e => setFilters({...filters,status:e.target.value})}>
          <option value=""><T>{"All statuses"}</T></option>{states.map(state => <option key={state} value={state}><T>{pretty(state)}</T></option>)}
        </select></label>
        {[["product","Product filter","text"],["employee","Employee ID","number"],["start","From","date"],["end","Through","date"]].map(([key,label,type]) =>
          <label key={key}><T>{label}</T><input type={type} value={filters[key]} onChange={e => setFilters({...filters,[key]:e.target.value})} /></label>)}
        <button className="secondary-btn"><T>{"Apply filters"}</T></button>
      </fieldset></form>
      {data && <div className="financial-buttons">
        {canDispatch && <button className="primary-btn" onClick={() => open("draft",draftFields())}><T>{"New transfer / نئی منتقلی"}</T></button>}
        {canReceive && <button className="secondary-btn" onClick={() => open("observation",{transfer_id:"",detail:"",reason:""})}><T>{"Record offline observation"}</T></button>}
        <button className="secondary-btn" onClick={exportCsv}><T>{group ? "Export all branch statuses (CSV)" : "Export CSV"}</T></button>
      </div>}
      {error && <p className="error" role="alert"><T>{error}</T></p>}
      {notice && <p role="status"><T>{notice}</T></p>}
      {!data && !error && <p role="status"><T>{"Loading transfers…"}</T></p>}
      {data && <div className="purchase-table"><table>
        <thead><tr><th><T>{"Transfer"}</T></th><th><T>{"Route"}</T></th><th><T>{"Status"}</T></th><th><T>{"Due"}</T></th><th><T>{"In transit"}</T></th></tr></thead>
        <tbody>{visible.map(item => <tr key={item.id}>
          <th scope="row"><button className="secondary-btn" onClick={() => {setSelected(item.id);setForm(null);}}><T>{pretty(item.kind)}</T> · {item.id.slice(0,8)}</button></th>
          <td>{item.source} → {item.destination}</td><td><T>{pretty(item.state)}</T><T>{item.overdue ? " · Overdue" : ""}</T></td>
          <td>{item.due}</td><td>{money(item.transit_value)}</td>
        </tr>)}</tbody>
      </table>{!visible.length && <p><T>{"No transfers match these filters."}</T></p>}</div>}
      {data?.observation_records.length > 0 && <details><summary><T>{"Non-posting receipt observations"}</T></summary><ul>
        {data.observation_records.map(item => <li key={item.id}>{item.transfer_id} · {item.detail} · {item.created_at}</li>)}
      </ul></details>}
      {transfer && <div className="financial-buttons">
        {[...sourceActions,...receiptActions].map(action => <button key={action} className="secondary-btn" onClick={() => doAction(action)}>{actionLabels[action]}</button>)}
        {inbound && owner && transfer.kind==="STOCK" && <button className="secondary-btn" onClick={() => open("pair",{product:"",local_product:"",reason:""})}><T>{"Pair destination product"}</T></button>}
        <button className="secondary-btn" onClick={() => window.print()}><T>{"Print slips"}</T></button>
      </div>}
    </section>
    {form && <section className="panel transfer-controls"><form onSubmit={submit}>
      <fieldset className="purchase-fields" disabled={busy}>
        <legend>{form.mode==="action" ? actionLabels[form.action] : {draft:"New transfer",observation:"Non-posting observation",pair:"Pair destination product"}[form.mode]}</legend>
        {form.mode==="draft" && <>
          <label><T>{"Kind"}</T><select value={form.kind} onChange={e => update("kind",e.target.value)}><option value="STOCK"><T>{"Stock"}</T></option><option value="FUNDS"><T>{"Funds"}</T></option></select></label>
          <label><T>{"Receiving branch"}</T><select required value={form.destination} onChange={e => update("destination",e.target.value)}><option value=""><T>{"Choose"}</T></option>
            {data.branches.filter(branch => branch.branch_code!==data.branch).map(branch => <option key={branch.branch_code} value={branch.branch_code}>{branch.name}</option>)}
          </select></label>
          <label><T>{"Due date"}</T><input type="date" value={form.due} onChange={e => update("due",e.target.value)} /></label>
          <label><T>{"Separate approval and receipt"}</T><input type="checkbox" checked={form.independent} onChange={e => update("independent",e.target.checked)} /></label>
          <label><T>{"Transport details"}</T><input value={form.transport} maxLength={200} onChange={e => update("transport",e.target.value)} /></label>
          <label><T>{"Notes"}</T><input value={form.notes} maxLength={200} onChange={e => update("notes",e.target.value)} /></label>
          {form.kind==="FUNDS" && <>
            <label><T>{"Amount (PKR)"}</T><input type="number" min="0.01" step="0.01" required value={form.amount} onChange={e => update("amount",e.target.value)} /></label>
            <label><T>{"Sending account"}</T><select required value={form.source_account} onChange={e => update("source_account",e.target.value)}>
              <option value=""><T>{"Choose"}</T></option>{fundsOptions.map(item => <option key={item.id} value={item.id}>{item.name} · <T>{methods[item.method]}</T></option>)}
            </select></label>
            <label><T>{"Receiving method"}</T><select required value={form.destination_method} onChange={e => update("destination_method",e.target.value)}>
              <option value=""><T>{"Choose"}</T></option>{Object.entries(methods).map(([value,label]) => <option key={value} value={value}><T>{label}</T></option>)}
            </select></label>
          </>}
        </>}
        {form.mode==="observation" && <>
          <label><T>{"Transfer ID"}</T><input required value={form.transfer_id} onChange={e => update("transfer_id",e.target.value)} /></label>
          <label><T>{"Observed stock or funds"}</T><input required maxLength={200} value={form.detail} onChange={e => update("detail",e.target.value)} /></label>
        </>}
        {form.mode==="pair" && <>
          <label><T>{"Sent product"}</T><select required value={form.product} onChange={e => update("product",e.target.value)}><option value=""><T>{"Choose"}</T></option>
            {dispatch.data.lines.map(line => <option key={line.product} value={line.product}><T>{line.label}</T> · {line.unit}</option>)}
          </select></label>
          <label><T>{"Destination product"}</T><select required value={form.local_product} onChange={e => update("local_product",e.target.value)}><option value=""><T>{"Choose"}</T></option>
            {data.products.map(item => <option key={item.product_id} value={item.product_id}>{item.name} · {item.unit}</option>)}
          </select></label>
        </>}
        {form.mode==="action" && form.action==="DISPATCH" && <label><T>{"Approved transport expense ID "}</T><input type="number" min="1" value={form.transport_expense}
          onChange={e => update("transport_expense",e.target.value)} /></label>}
        {form.mode==="action" && form.action==="RESTOCK" && <label><T>{"Authorized return"}</T><select required value={form.return_event} onChange={e => update("return_event",e.target.value)}>
          <option value=""><T>{"Choose"}</T></option>{transfer.events.filter(item => item.action==="RETURN" &&
            !transfer.events.some(s => s.action==="RESTOCK" && s.data.reference===item.event_id)).map(item =>
              <option key={item.event_id} value={item.event_id}>{item.event_id}</option>)}
        </select></label>}
        {claimAction && transfer.kind==="FUNDS" && <>
          {form.action!=="DISPUTE" && <label><T>{"Confirmed or resolved amount (PKR)"}</T><input type="number" step="0.01" min="0.01" required value={form.amount} onChange={e => update("amount",e.target.value)} /></label>}
          {["RECEIVE","DISPUTE"].includes(form.action) && <label><T>{"Funds discrepancy (PKR)"}</T><input type="number" step="0.01" min="0" value={form.discrepancy} onChange={e => update("discrepancy",e.target.value)} /></label>}
          {form.action==="RECEIVE" && <label><T>{"Receiving account"}</T><select required value={form.destination_account} onChange={e => update("destination_account",e.target.value)}>
            <option value=""><T>{"Choose"}</T></option>{fundsOptions.filter(item => item.method===dispatch.data.destination_method).map(item => <option key={item.id} value={item.id}>{item.name}</option>)}
          </select></label>}
        </>}
        {showConfirmation && <>
          <label><T>{"Funds reference"}</T><input required maxLength={200} value={form.reference} onChange={e => update("reference",e.target.value)} /></label>
          <label><T>{"I verified these funds"}</T><input type="checkbox" required checked={form.confirmed} onChange={e => update("confirmed",e.target.checked)} /></label>
        </>}
        <label><T>{"Reason or discrepancy explanation"}</T><input required maxLength={200} value={form.reason} onChange={e => update("reason",e.target.value)} /></label>
      </fieldset>
      {(form.mode==="draft" && form.kind==="STOCK" || claimAction && transfer.kind==="STOCK") && <fieldset className="purchase-fields transfer-lines" disabled={busy}>
        <legend><T>{"Products and quantities"}</T></legend>
        {form.lines.map((line,index) => <div className="transfer-line" key={line.product || index}>
          {form.mode==="draft" ? <label><T>{"Product"}</T><select required value={line.product_id} onChange={e => editLine(index,"product_id",e.target.value)}><option value=""><T>{"Choose"}</T></option>
            {data.products.map(item => <option key={item.product_id} value={item.product_id}>{item.name}</option>)}
          </select></label> : <strong><T>{line.label}</T></strong>}
          <label><T>{"Unit"}</T><input required value={line.unit} onChange={e => editLine(index,"unit",e.target.value)} /></label>
          {(form.mode==="draft" ? ["quantity"] : form.action==="DISPUTE" ? ["missing","damaged","incorrect"] : form.action==="RECEIVE" ?
            ["quantity","missing","damaged","incorrect"] : ["quantity"]).map(key => <label key={key}><T>{pretty(key)}</T><input type="number" min="0" step="0.001"
            required={form.mode==="draft"} value={line[key]} onChange={e => editLine(index,key,e.target.value)} /></label>)}
          {form.mode==="draft" && form.lines.length>1 && <button type="button" className="secondary-btn" onClick={() => update("lines",form.lines.filter((_,i) => i!==index))}><T>{"Remove product"}</T></button>}
        </div>)}
        {form.mode==="draft" && <button type="button" className="secondary-btn" onClick={() => update("lines",[...form.lines,emptyLine()])}><T>{"Add product"}</T></button>}
      </fieldset>}
      <button className="primary-btn" disabled={busy}><T>{busy ? "Saving…" : "Save"}</T></button>
      <button type="button" className="secondary-btn" disabled={busy} onClick={() => setForm(null)}><T>{"Close form"}</T></button>
    </form></section>}
    {transfer && <TransferDocument transfer={transfer} />}
  </div>;
}
