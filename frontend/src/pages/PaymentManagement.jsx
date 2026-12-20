// text-localized
import {T} from "../ui/Language";
import { useEffectEvent, useEffect, useRef, useState } from "react";
import { Link, useOutletContext } from "react-router-dom";
import api from "../services/api";
import { methods } from "./PaymentFields";
import { formatPrice } from "./inventoryPresentation";
import "./PointOfSale.css";

const statuses = ["PENDING_VERIFICATION", "VERIFIED", "REJECTED", "READY_FOR_RELEASE"];
const label = value => value.replaceAll("_", " ");
const empty = { name: "", method: "CASH", identifier_last4: "" };
const timestamp = new Intl.DateTimeFormat("en-PK", {
  timeZone: "Asia/Karachi", dateStyle: "medium", timeStyle: "short"
});
const localTime = value => timestamp.format(new Date(value.replace(" ", "T") + "Z"));

export default function PaymentManagement() {
  const employee = useOutletContext();
  const allowed = employee.permissions.includes("verify_payments");
  const owner = employee.permissions.includes("payment_accounts");
  const [status, setStatus] = useState(statuses[0]);
  const [day, setDay] = useState("");
  const [summary, setSummary] = useState(null);
  const [result, setResult] = useState(null);
  const [accounts, setAccounts] = useState([]);
  const [account, setAccount] = useState(empty);
  const [selected, setSelected] = useState(null);
  const [reason, setReason] = useState("");
  const [checked, setChecked] = useState(false);
  const [invoice, setInvoice] = useState(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [notice, setNotice] = useState("");
  const operation = useRef(null);
  const locked = useRef(false);
  const readVersion = useRef(0);

  const report = failure => setError(failure.response?.data?.error?.message || "Cannot reach the local store system. Please retry.");

  async function load(cursor, append = false) {
    const version = ++readVersion.current;
    try {
      const [{data: list}, {data: totals}, accountResponse] = await Promise.all([
        api.get(status === "READY_FOR_RELEASE" ? "/payments/release-queue" : "/payments/verification", {params: {status, before_id: cursor}, timeout: 10000}),
        api.get("/payments/summary", {params: {day: day || undefined}, timeout: 10000}),
        owner ? api.get("/payments/accounts", {params: {include_inactive: true}, timeout: 10000}) : null
      ]);
      if (version !== readVersion.current) return;
      setResult(previous => append ? {...list, records: [...previous.records, ...list.records]} : list);
      setSummary(totals);
      if (accountResponse) setAccounts(accountResponse.data);
    } catch (failure) {
      if (version === readVersion.current) report(failure);
    }
  }

  const loadCurrent=useEffectEvent(()=>load());
  useEffect(() => {
    if (allowed) loadCurrent();
    return () => { readVersion.current += 1; };
  }, [allowed, owner, day, status]);

  async function save(action, success) {
    if (locked.current) return;
    locked.current = true;
    setBusy(true);
    setError("");
    setNotice("");
    try {
      const {data} = await action();
      success(data);
      operation.current = null;
      await load();
    } catch (failure) { report(failure); }
    finally {
      locked.current = false;
      setBusy(false);
    }
  }

  function post(path, body) {
    const signature = JSON.stringify([path, body]);
    if (operation.current?.signature !== signature) operation.current = {signature, id: crypto.randomUUID()};
    return api.post(path, {...body, operation_id: operation.current.id}, {timeout: 10000});
  }

  if (!allowed) return <section className="panel"><h1><T>{"Payment Verification"}</T></h1><p><T>{"This feature requires payment verification permission."}</T></p></section>;

  return <main className="payment-management">
    <section className="panel">
      <h1><T>{"Payment Verification "}</T><small lang="ur" dir="rtl">ادائیگی کی تصدیق</small></h1>
      {employee.permissions.includes("credit_manage") && <Link to="/customers" state={{attention:"repayments"}}><T>{"Review pending Udhaar repayments"}</T></Link>}
      {summary && <p><T>{"Active branch · "}</T>{summary.branch}</p>}
      {error && <p className="error" role="alert"><T>{error}</T> <button className="secondary-btn" onClick={() => { setError(""); load(); }}><T>{"Refresh"}</T></button></p>}
      {notice && <p role="status"><T>{notice}</T></p>}
      <h2><T>{"Daily payment summary "}</T><small lang="ur" dir="rtl">روزانہ کی ادائیگیاں</small></h2>
      <label><T>{"Business date (Pakistan) "}</T><input type="date" value={day || summary?.day || ""} onChange={e => setDay(e.target.value)} /></label>
      {summary && <dl className="payment-summary">
        {Object.entries(summary.confirmed_by_method).map(([method, amount]) => <div key={method}>
          <dt><T>{method === "CASH" ? "Cash received" : "Verified " + methods[method]}</T></dt><dd>{formatPrice(amount)}</dd>
        </div>)}
        {Object.entries({confirmed_receipts: "Total confirmed receipts", pending: "Pending digital payments", rejected: "Rejected payments",
          refunds_confirmed: "Confirmed customer refunds", outstanding: "Outstanding on invoices issued", sales_revenue: "Revenue from goods and services released"}).map(([key, title]) =>
          <div key={key}><dt><T>{title}</T></dt><dd>{formatPrice(summary[key])}</dd></div>)}
      </dl>}
    </section>
    <section className="panel">
      <h2><T>{"Digital payment records"}</T></h2>
      <label><T>{"Status "}</T><select value={status} disabled={busy} onChange={e => { setStatus(e.target.value); setSelected(null); setResult(null); }}>
        {statuses.map(value => <option key={value} value={value}><T>{label(value)}</T></option>)}
      </select></label>
      {invoice && <div className="held-invoice-actions">
        <strong>{invoice.invoice_number} · <T>{label(invoice.invoice_payment_status)}</T> · <T>{invoice.status === "HELD" ? "Goods held" : "Released"}</T></strong>
        <p><T>{"Outstanding "}</T>{formatPrice(invoice.outstanding_amount)}</p>
        {invoice.status === "HELD" && (invoice.invoice_payment_status === "PAID" || invoice.credit_release_ready) && <button type="button" className="primary-btn" disabled={busy}
          onClick={() => save(() => post(`/payments/invoices/${invoice.id}/release`, {}), data => {
            setInvoice(data); setNotice("Goods release recorded.");
          })}><T>{"Confirm Goods Release"}</T></button>}
      </div>}
      {result?.records.length === 0 && <p><T>{"No payments with this status at this branch."}</T></p>}
      {status === "READY_FOR_RELEASE" ? result?.records.map(row => <article className="payment-record" key={row.id}>
        <strong>{row.invoice_number} ? {formatPrice(row.total)}</strong>{" "}
        <button className="secondary-btn" disabled={busy} onClick={() => save(
          () => api.get(`/payments/invoices/${row.id}`, {timeout: 10000}), setInvoice)}><T>{"View invoice settlement"}</T></button>
      </article>) : result?.records.map(row => <article className="payment-record" key={row.id}>
        <strong>{row.invoice_number} · <T>{methods[row.method]}</T> · {formatPrice(row.amount)}</strong>
        <p>{row.branch_name} · {row.account_name} · <T>{label(row.status)}</T></p>
        <p><T>{"Reference "}</T>{row.transaction_reference}<T>{" · Recorded by "}</T>{row.recorder} · {localTime(row.recorded_at)}</p>
        {row.verifier && <p>{row.source} · {row.verifier} · {localTime(row.decided_at)} {row.reason && `· ${row.reason}`}</p>}
        {row.status === "VERIFIED" && <button className="secondary-btn" disabled={busy}
          onClick={() => save(() => api.get(`/payments/invoices/${row.sale_id}`, {timeout: 10000}), setInvoice)}><T>{"View invoice settlement"}</T></button>}
        {row.status === statuses[0] && (selected === row.id ? <div className="payment-review">
          <label><input type="checkbox" checked={checked} onChange={e => setChecked(e.target.checked)} /><T>{" I checked the receiving account and matched this payment."}</T></label>
          <label><T>{"Rejection reason "}</T><small lang="ur" dir="rtl">مسترد کرنے کی وجہ</small>
            <input value={reason} maxLength={200} onChange={e => setReason(e.target.value)} />
          </label>
          {[["VERIFIED", "Verify payment", checked], ["REJECTED", "Reject payment", reason.trim()]].map(([decision, title, valid]) =>
            <button key={decision} className={decision === "VERIFIED" ? "primary-btn" : "secondary-btn"} disabled={busy || !valid}
              onClick={() => save(() => post(`/payments/${row.id}/decision`, {
                decision, confirmed: decision === "VERIFIED", reason: decision === "REJECTED" ? reason.trim() : null
              }), data => { setSelected(null); setInvoice(data); setNotice(`Payment ${decision.toLowerCase()}.`); })}><T>{title}</T></button>)}
          <button className="secondary-btn" disabled={busy} onClick={() => setSelected(null)}><T>{"Cancel review"}</T></button>
        </div> : <button className="secondary-btn" disabled={busy} onClick={() => {
          setSelected(row.id); setReason(""); setChecked(false);
        }}><T>{"Review payment"}</T></button>)}
      </article>)}
      {result?.next_before_id && <button className="secondary-btn" disabled={busy} onClick={() => load(result.next_before_id, true)}><T>{"Load older records"}</T></button>}
    </section>
    {owner && <section className="panel">
      <h2><T>{"Receiving accounts "}</T><small lang="ur" dir="rtl">وصولی کے اکاؤنٹس</small></h2>
      <ul className="payment-accounts">{accounts.map(row => <li key={row.id}>
        {row.name} · <T>{methods[row.method]}</T> {row.masked_identifier} · <T>{row.active ? "Active" : "Inactive"}</T>
        <button className="secondary-btn" disabled={busy} onClick={() => save(
          () => api.put(`/payments/accounts/${row.id}`, {active: !row.active}, {timeout: 10000}),
          () => setNotice("Account status updated.")
        )}><T>{row.active ? "Deactivate" : "Activate"}</T></button>
      </li>)}</ul>
      <form className="payment-allocation" onSubmit={event => {
        event.preventDefault();
        save(() => api.post("/payments/accounts", {...account, identifier_last4: account.identifier_last4.trim() || null}, {timeout: 10000}),
          () => { setAccount(empty); setNotice("Receiving account added."); });
      }}>
        <label><T>{"Account name "}</T><input required maxLength={80} value={account.name} onChange={e => setAccount({...account, name: e.target.value})} /></label>
        <label><T>{"Account type "}</T><select value={account.method} onChange={e => setAccount({...account, method: e.target.value})}>
          {Object.entries(methods).map(([key, title]) => <option key={key} value={key}><T>{title}</T></option>)}
        </select></label>
        <label><T>{"Last four only (optional) "}</T><input pattern="[A-Za-z0-9]{4}" maxLength={4} value={account.identifier_last4}
          onChange={e => setAccount({...account, identifier_last4: e.target.value})} /></label>
        <button className="primary-btn" disabled={busy}><T>{"Add receiving account"}</T></button>
      </form>
    </section>}
  </main>;
}
