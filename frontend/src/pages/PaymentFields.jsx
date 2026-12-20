// text-localized
import {T} from "../ui/Language";
import { useState } from "react";
import api from "../services/api";
import { formatPrice } from "./inventoryPresentation";
import { paisa } from "./inventoryValidation";

export const methods = Object.freeze({ CASH: "Cash", JAZZCASH: "JazzCash", EASYPAISA: "EasyPaisa", BANK_TRANSFER: "Bank transfer" });
export const emptyAllocation = (method = "CASH") => ({ method, account_id: "", amount: "", cash_received: "", transaction_reference: "" });

export function allocationsReady(rows, total) {
  return rows.length > 0 && rows.every(row =>
    row.account_id && paisa(row.amount) > 0 &&
    (row.method === "CASH" ? paisa(row.cash_received) >= paisa(row.amount) : Boolean(row.transaction_reference.trim()))
  ) && rows.reduce((sum, row) => sum + paisa(row.amount), 0) === total;
}

export function serializeAllocations(rows) {
  return rows.map(row => ({
    method: row.method, account_id: Number(row.account_id), amount: row.amount.trim(),
    ...(row.method === "CASH" ? { cash_received: row.cash_received.trim() } : { transaction_reference: row.transaction_reference.trim() })
  }));
}

export function AllocationFields({ rows, onChange, accounts, disabled }) {
  function update(index, patch) {
    onChange(rows.map((row, i) => i === index ? { ...row, ...patch } : row));
  }
  return (
    <fieldset className="payment-allocations" disabled={disabled}>
      {rows.map((row, index) => (
        <div className="payment-allocation" key={index}>
          <label><T>{"Method "}</T><small lang="ur" dir="rtl">طریقہ</small>
            <select value={row.method} onChange={event => update(index, emptyAllocation(event.target.value))}>
              {Object.entries(methods).map(([key,label]) => <option key={key} value={key}><T>{label}</T></option>)}
            </select>
          </label>
          <label><T>{"Receiving account\n            "}</T><select value={row.account_id} onChange={event => update(index,{account_id:event.target.value})}>
              <option value=""><T>{"Choose an account"}</T></option>
              {accounts.filter(account => account.method === row.method).map(account => <option key={account.id} value={account.id}>
                {account.name}{account.masked_identifier && ` (${account.masked_identifier})`}
              </option>)}
            </select>
          </label>
          <label><T>{"Allocated amount (PKR)"}</T><input inputMode="decimal" value={row.amount} onChange={event => update(index,{amount:event.target.value})} /></label>
          {row.method === "CASH"
            ? <label><T>{"Cash tendered (PKR)"}</T><input inputMode="decimal" value={row.cash_received} onChange={event => update(index,{cash_received:event.target.value})} /></label>
            : <label><T>{"Transaction reference "}</T><small lang="ur" dir="rtl">ادائیگی کا حوالہ</small>
              <input value={row.transaction_reference} maxLength={100} autoComplete="off" onChange={event => update(index,{transaction_reference:event.target.value})} />
            </label>}
          {rows.length > 1 && <button type="button" className="secondary-btn" onClick={() => onChange(rows.filter((_, i) => i !== index))}><T>{"Remove payment"}</T></button>}
        </div>
      ))}
      {rows.length < 20 && <button type="button" className="secondary-btn" onClick={() => onChange([...rows,emptyAllocation("JAZZCASH")])}><T>{"Add payment"}</T></button>}
    </fieldset>
  );
}

export function HeldInvoiceActions({ sale, accounts, canRelease, onResult }) {
  const [adding, setAdding] = useState(false);
  const [rows, setRows] = useState(() => [emptyAllocation()]);
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);
  const [operation, setOperation] = useState(null);
  const unallocated = paisa(sale.unallocated_amount);
  const releaseReady = sale.invoice_payment_status === "PAID" || sale.credit_release_ready;
  if (sale.status !== "HELD") return null;

  async function commit(release) {
    if (busy) return;
    const signature = release ? "release" : JSON.stringify(serializeAllocations(rows));
    const key = operation?.signature === signature ? operation.id : crypto.randomUUID();
    setOperation({id:key,signature});
    setBusy(true);
    setError("");
    try {
      const {data} = await api.post(`/payments/invoices/${sale.id}/${release ? "release" : "allocations"}`, {
        operation_id:key, ...(!release && {payments:serializeAllocations(rows)})
      }, {timeout:10000});
      setAdding(false);
      setOperation(null);
      onResult(data);
    } catch (failure) {
      setError(failure.response?.data?.error?.message || "Cannot reach the local backend. Retry from this invoice.");
    } finally { setBusy(false); }
  }

  return <div className="held-invoice-actions">
    <strong><T>{"Goods held · "}</T><span lang="ur" dir="rtl">سامان روکیں</span></strong>
    <p><T>{releaseReady ? "Confirmed payment and approved credit cover this invoice. An authorized employee can release the goods." : "Resolve payment verification before releasing goods."}</T></p>
    {error && <p className="error" role="alert"><T>{error}</T></p>}
    {unallocated > 0 && <button type="button" className="secondary-btn" onClick={() => setAdding(value => !value)}>
      <T>{adding ? "Close replacement" : `Record remaining payment (${formatPrice(sale.unallocated_amount)})`}</T>
    </button>}
    {adding && <>
      <AllocationFields rows={rows} onChange={setRows} accounts={accounts} disabled={busy} />
      <button type="button" className="primary-btn" disabled={busy || !allocationsReady(rows,unallocated)} onClick={() => commit(false)}><T>{"Record payment"}</T></button>
    </>}
    {canRelease && releaseReady &&
      <button type="button" className="primary-btn" disabled={busy} onClick={() => commit(true)}><T>{"Confirm Goods Release"}</T></button>}
  </div>;
}
