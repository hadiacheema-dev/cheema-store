// text-localized
import {T} from "../ui/Language";
import { useEffect, useRef, useState } from "react";
import { useOutletContext } from "react-router-dom";
import api from "../services/api";
import { formatPrice } from "./inventoryPresentation";
import { methods } from "./PaymentFields";
import "./Purchases.css";

const actions = {
  transfers: "Internal transfer",
  "equity/CAPITAL": "Owner capital contribution",
  "equity/WITHDRAWAL": "Owner funds withdrawal",
  "inventory-withdrawals": "Owner inventory withdrawal",
  "customer-refunds": "Customer refund",
  "supplier-refunds": "Supplier refund",
  "supplier-credits": "Apply supplier credit",
  "balance-checks": "Verified balance observation"
};
const label = value => value?.toLowerCase().replaceAll("_", " ").replace(/^./, letter => letter.toUpperCase());
const money = value => {
  const amount = BigInt(value);
  const digits = (amount < 0n ? -amount : amount).toString().padStart(3, "0");
  return formatPrice((amount < 0n ? "-" : "") + digits.slice(0, -2) + "." + digits.slice(-2));
};
const utc = new Intl.DateTimeFormat("en-PK", {dateStyle:"medium", timeStyle:"short", timeZone:"Asia/Karachi"});
const time = value => utc.format(new Date(value.replace(" ", "T") + "Z"));

function Field({title, value, change, ...props}) {
  return <label><T>{title}</T><input value={value || ""} onChange={e => change(e.target.value)} {...props} /></label>;
}

function Select({title, value, change, options}) {
  return <label><T>{title}</T><select value={value || ""} required onChange={event => change(event.target.value)}>
    <option value=""><T>{"Choose"}</T></option>
    {options.map(([id,name]) => <option key={id} value={id}><T>{name}</T></option>)}
  </select></label>;
}

export default function Funds() {
  const employee = useOutletContext();
  const allowed = employee.permissions.includes("funds_management");
  const [overview,setOverview] = useState(null);
  const [mode,setMode] = useState("");
  const [form,setForm] = useState({});
  const [review,setReview] = useState(null);
  const [products,setProducts] = useState([]);
  const [paymentSources,setPaymentSources] = useState([]);
  const [invoice,setInvoice] = useState("");
  const [history,setHistory] = useState(null);
  const [error,setError] = useState("");
  const [notice,setNotice] = useState("");
  const [busy,setBusy] = useState(false);
  const lock = useRef(false);
  const op = useRef(null);

  async function load(cursor) {
    const {data} = await api.get("/funds",{params:{before_id:cursor},timeout:10000});
    setOverview(data);
  }

  async function run(action) {
    if (lock.current) return;
    lock.current = true; setBusy(true); setError("");
    try { await action(); }
    catch (failure) {
      setError(failure.response?.data?.error?.message || "Cannot reach the local system. Retry the same request.");
    } finally { lock.current = false; setBusy(false); }
  }

  async function submit(path, body) {
    const signature = JSON.stringify([path,body]);
    if (op.current?.signature !== signature) op.current = {signature,id:crypto.randomUUID()};
    await api.post("/funds/" + path,{...body,operation_id:op.current.id},{timeout:10000});
    op.current = null;
    setForm({}); setReview(null); setNotice("Financial record saved.");
    await load();
  }

  useEffect(() => { if (allowed) run(load); },[allowed]);

  function selectMode(value) {
    setMode(value); setForm({}); setReview(null); setNotice(""); setPaymentSources([]);
    if (value==="inventory-withdrawals") run(async () => {
      const {data} = await api.get("/products",{timeout:10000});
      setProducts(data.filter(item => item.product_type!=="SERVICE"));
    });
  }

  async function ledger(accountId, cursor) {
    const {data} = await api.get(`/funds/accounts/${accountId}/history`,{params:{before_id:cursor},timeout:10000});
    setHistory({...data,accountId});
  }

  if (!allowed) return <section className="panel"><h1><T>{"Funds Management"}</T></h1><p><T>{"Funds access requires an explicit permission."}</T></p></section>;
  const accounts = overview?.accounts ?? [];
  const accountLabel = id => accounts.find(item => item.id===id)?.name || "—";
  const fundsOptions = accounts.filter(item => item.active || mode==="balance-checks").map(item => [item.id,item.name]);
  const change = (key,value) => setForm(current => ({...current,[key]:value}));
  const field = (title,key,props={}) => <Field {...props} title={title} value={form[key]} change={value => change(key,value)} />;
  const select = (title,key,options=fundsOptions) => <Select title={title} value={form[key]} change={value => change(key,value)} options={options} />;
  const product = products.find(item => item.id===Number(form.product_id));
  const body = () => Object.fromEntries(Object.entries(form).map(([key,value]) =>
    [key, ["source_account","destination_account","account_id","product_id","payment_id","source_purchase","destination_purchase"].includes(key) ? Number(value) : value]));
  const byAccount = mode?.startsWith("equity/") || mode==="balance-checks";
  const throughAccount = mode==="transfers" || mode==="supplier-refunds";
  const supplier = mode==="supplier-refunds" || mode==="supplier-credits";

  return <div className="purchase-page">
    <section className="panel">
      <h1><T>{"Funds Management "}</T><small lang="ur" dir="rtl">رقوم کا انتظام</small></h1>
      {overview && <p>{overview.branch}<T>{" / Funds in transit "}</T>{money(overview.funds_in_transit)}</p>}
      {busy && <p role="status"><T>{"Working…"}</T></p>}
      {notice && <p role="status"><T>{notice}</T></p>}
      {error && <p role="alert" className="error"><T>{error}</T> <button className="secondary-btn" onClick={() => run(load)}><T>{"Refresh"}</T></button></p>}
      <p><T>{"Ledger balances reflect recorded activity. A manually verified balance is a separate snapshot at the displayed time."}</T></p>
      <div className="purchase-table"><table><thead><tr><th><T>{"Funds account"}</T></th><th><T>{"Recorded ledger"}</T></th><th><T>{"Last verified balance"}</T></th><th><T>{"History"}</T></th></tr></thead>
        <tbody>{accounts.map(item => <tr key={item.id}>
          <td>{item.name} / <T>{methods[item.method]}</T>{!item.active && " / Inactive"}</td>
          <td>{money(item.ledger_balance)}{!item.opening_status && <small><T>{" / Opening unverified"}</T></small>}</td>
          <td><T>{item.verified_balance ? <>{money(item.verified_balance.amount)} / {time(item.verified_balance.created_at)}<br />{item.verified_balance.reason}</> : "Unverified"}</T></td>
          <td><button className="secondary-btn" disabled={busy} onClick={() => run(() => ledger(item.id))}><T>{"Account History"}</T></button></td>
        </tr>)}</tbody></table></div>
      {history && <div><h2>{accountLabel(history.accountId)}<T>{" / Ledger history"}</T></h2>
        <ul>{history.records.map(row => <li key={row.entry_id}>{row.business_date} / <T>{label(row.reference_type)}</T> {row.reference_id}
          {" / "}{row.description} / {money(row.amount)}</li>)}</ul>
        {!history.records.length && <p><T>{"No entries on this page."}</T></p>}
        {history.next_before_id && <button className="secondary-btn" disabled={busy} onClick={() => run(() => ledger(history.accountId,history.next_before_id))}><T>{"Older entries"}</T></button>}
      </div>}
    </section>

    <section className="panel">
      <h2><T>{"Record a financial event "}</T><small lang="ur" dir="rtl">مالی ریکارڈ درج کریں</small></h2>
      <label><T>{"Operation"}</T><select disabled={busy} value={mode} onChange={e => selectMode(e.target.value)}>
        <option value=""><T>{"Choose operation"}</T></option>{Object.entries(actions).map(([key,title]) => <option key={key} value={key}><T>{title}</T></option>)}
      </select></label>
      {mode==="customer-refunds" && <form onSubmit={event => {
        event.preventDefault();
        run(async () => {
          const {data} = await api.get("/funds/refund-sources",{params:{invoice_number:invoice.trim()},timeout:10000});
          setPaymentSources(data); if (!data.length) setNotice("No eligible payments found.");
        });
      }}><Field title="Find invoice number" value={invoice} change={setInvoice} /><button className="secondary-btn" disabled={busy}><T>{"Find Eligible Payments"}</T></button></form>}
      {mode && <form onSubmit={event => {
        event.preventDefault();
        run(() => submit(mode, {...body(), ...(product && mode==="inventory-withdrawals" ? {unit:product.unit} : {})}));
      }}>
        <fieldset className="purchase-fields" disabled={busy}>
          <legend>{actions[mode]}</legend>
          {byAccount && select("Funds account","account_id")}
          {mode==="transfers" && select("Source funds account","source_account")}
          {throughAccount && select("Destination funds account","destination_account")}
          {supplier && field("Original purchase number (digits after PUR-)","source_purchase",{required:true,inputMode:"numeric",pattern:"[0-9]+"})}
          {mode==="supplier-credits" && field("Payable purchase number (digits after PUR-)","destination_purchase",{required:true,inputMode:"numeric",pattern:"[0-9]+"})}
          {mode==="customer-refunds" && select("Confirmed payment","payment_id",paymentSources.map(item =>
            [item.id,`${item.invoice_number} / ${methods[item.method]} / available ${money(item.available)}`]))}
          {mode==="inventory-withdrawals" ? <>
            {select("Merchandise","product_id",products.map(item => [item.id,`${item.name} / ${item.stock_quantity} ${item.unit}`]))}
            {field(`Quantity (${product?.unit || "stock unit"})`,"quantity",{required:true,inputMode:"decimal"})}
          </> : field("Amount (PKR)","amount",{required:true,inputMode:"decimal",pattern:"[0-9]+([.][0-9]{1,2})?"})}
          {!["supplier-credits","inventory-withdrawals"].includes(mode) &&
            field("Transaction or evidence reference","reference",{maxLength:100,required:mode==="transfers"})}
          {field("Reason","reason",{required:true,maxLength:200})}
          <button className="primary-btn"><T>{mode==="customer-refunds" ? "Request Refund" : "Record Event"}</T></button>
        </fieldset>
      </form>}
    </section>

    <details className="panel">
      <summary><T>{"Verification and corrections"}</T></summary>
      <p><T>{"Verify transfers or refunds against physical funds or provider records. For a failed transfer, reject it after verifying that funds never left or have returned."}</T></p>
      <ul>{overview?.events.map(item => {
        const reversible = item.status==="CONFIRMED" && ["TRANSFER","CAPITAL","WITHDRAWAL","SUPPLIER_CREDIT"].includes(item.kind) && !item.reversed_by;
        const pending = ["REQUESTED","PENDING_VERIFICATION"].includes(item.status);
        return <li key={item.id}>
          <strong>#{item.id} / <T>{label(item.kind)}</T> / {money(item.amount)} / <T>{label(item.status)}</T></strong>
          <p>{item.employee} / {time(item.created_at)} / {item.reason}</p>
          <p>{item.source_account && "From " + accountLabel(item.source_account) + " / "}
            {item.destination_account && "To " + accountLabel(item.destination_account) + " / "}
            {item.reference}{item.customer_payment && " / Payment " + item.customer_payment}
            {item.source_purchase && " / PUR-" + item.source_purchase}{item.destination_purchase && " → PUR-" + item.destination_purchase}
            {item.original_event && " / Reverses #" + item.original_event}{item.reversed_by && " / Reversed by #" + item.reversed_by}</p>
          {item.decisions.map(decision => <p key={decision.id}><T>{label(decision.status)}</T> / {decision.employee} / {time(decision.created_at)}
            {" / "}{decision.reason}{decision.reference && " / " + decision.reference}</p>)}
          {(pending || reversible) && <button className="secondary-btn" disabled={busy} onClick={() => {
            setReview({item,status:reversible ? "CONFIRMED" : "",reference:"",reason:"",checked:false,reversible});
          }}><T>{reversible ? "Reverse Event" : "Review Event"}</T></button>}
          {review?.item.id===item.id && <form onSubmit={event => {
            event.preventDefault();
            const {status,reference,reason,checked} = review;
            run(() => submit(`events/${item.id}/${reversible ? "reverse" : "decision"}`,{status,reference,reason,checked}));
          }}><fieldset className="purchase-fields" disabled={busy}>
            {!reversible && <Select title="Decision" value={review.status} change={status => setReview({...review,status})}
              options={[[item.status==="REQUESTED" ? "PENDING_VERIFICATION" : "CONFIRMED",item.status==="REQUESTED" ? "Record payout for verification" : "Confirm after checking"],["REJECTED","Reject"]]} />}
            <Field title="Evidence reference" value={review.reference} change={reference => setReview({...review,reference})} maxLength={100} />
            <Field title="Verification or reversal reason" required maxLength={200} value={review.reason} change={reason => setReview({...review,reason})} />
            {(reversible || review.status==="CONFIRMED" || (review.status==="REJECTED" && item.status==="PENDING_VERIFICATION")) &&
              <label><input type="checkbox" required checked={review.checked} onChange={event => setReview({...review,checked:event.target.checked})} /><T>{"I checked the physical funds or provider records."}</T></label>}
            <button className="primary-btn"><T>{"Save Decision"}</T></button>
            <button type="button" className="secondary-btn" onClick={() => setReview(null)}><T>{"Cancel"}</T></button>
          </fieldset></form>}
        </li>;
      })}</ul>
      {overview?.next_before_id && <button className="secondary-btn" disabled={busy} onClick={() => run(() => load(overview.next_before_id))}><T>{"Older events"}</T></button>}
    </details>
  </div>;
}
