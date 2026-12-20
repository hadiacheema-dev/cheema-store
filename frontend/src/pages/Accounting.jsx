// text-localized
import {T} from "../ui/Language";
import { useEffectEvent, useEffect, useRef, useState } from "react";
import { useOutletContext } from "react-router-dom";
import api from "../services/api";
import { formatPrice } from "./inventoryPresentation";
import "./Purchases.css";

const views = ["Profit and Loss", "Trial Balance", "General Ledger", "Chart of Accounts", "Opening Balances", "Migration Reconciliation"];
const sections = {
  ASSET:"Assets", LIABILITY:"Liabilities", EQUITY:"Equity", REVENUE:"Revenue",
  COST_OF_GOODS_SOLD:"Cost of goods sold", OPERATING_EXPENSE:"Operating expenses"
};
const readable = value => value.toLowerCase().replaceAll("_"," ").replace(/^./, first => first.toUpperCase());
function amountInput(value) {
  const digits = BigInt(value).toString().padStart(3,"0");
  return digits.slice(0,-2) + "." + digits.slice(-2);
}
function price(value) {
  const amount = BigInt(value);
  const sign = amount < 0n ? "-" : "";
  const digits = (amount < 0n ? -amount : amount).toString().padStart(3,"0");
  return formatPrice(sign + digits.slice(0,-2) + "." + digits.slice(-2));
}

export default function Accounting() {
  const employee = useOutletContext();
  const allowed = employee.permissions.includes("accounting");
  const [view,setView] = useState(views[0]);
  const [filters,setFilters] = useState({start:"",end:""});
  const [result,setResult] = useState(null);
  const [error,setError] = useState("");
  const [busy,setBusy] = useState(false);
  const request = useRef(0);
  const saving = useRef(false);
  const operation = useRef(null);
  const [opening,setOpening] = useState(null);
  const [notice,setNotice] = useState("");
  async function load(cursor) {
    const current = ++request.current;
    setError(""); setBusy(true);
    const route = { "Profit and Loss":"profit-loss", "Trial Balance":"trial-balance", "General Ledger":"ledger", "Chart of Accounts":"accounts", "Opening Balances":"opening-balances", "Migration Reconciliation":"reconciliation" }[view];
    const params = view === views[0] ? {start:filters.start || undefined,end:filters.end || undefined} :
      view === views[1] ? {through:filters.end || undefined} : {before_id:cursor};
    try {
      const {data} = await api.get("/accounting/" + route, {params, timeout:10000});
      if (current===request.current) setResult(data);
    } catch (failure) {
      if (current===request.current) setError(failure.response?.data?.error?.message || "Unable to load the local accounting report.");
    } finally { if (current===request.current) setBusy(false); }
  }
  const loadCurrent=useEffectEvent(()=>load());
  useEffect(() => {
    if (allowed) { setResult(null); setOpening(null); setNotice(""); loadCurrent(); }
    return () => { request.current += 1; };
  },[view,allowed]);
  function chooseOpening(row) {
    setNotice("");
    setOpening({
      account_code:row.code,
      amount:row.estimate === null ? "" : amountInput(row.estimate),
      effective_date:row.estimate_date || (row.first_activity && row.first_activity <= result.today ? row.first_activity : ""),
      reason:""
    });
  }
  async function approve(event) {
    event.preventDefault();
    if (saving.current) return;
    const signature = JSON.stringify(opening);
    if (operation.current?.signature !== signature) operation.current = {signature,id:crypto.randomUUID()};
    saving.current = true;
    setBusy(true); setError(""); setNotice("");
    try {
      const {data} = await api.post("/accounting/opening-balances",{...opening,operation_id:operation.current.id},{timeout:10000});
      setNotice(readable(data.status));
      setOpening(null);
      operation.current = null;
      await load();
    } catch (failure) {
      setError(failure.response?.data?.error?.message || "Unable to confirm the opening balance. Retry the same request.");
    } finally {
      saving.current = false;
      setBusy(false);
    }
  }
  if (!allowed) return <section className="panel"><h1><T>{"Accounting"}</T></h1><p><T>{"Accounting reports require owner access."}</T></p></section>;
  return <section className="panel purchase-page">
    <h1><T>{"Accounting "}</T><small lang="ur" dir="rtl">حساب کتاب</small></h1>
    <nav aria-label="Accounting reports">{views.map(item => <button key={item} disabled={busy} className={item===view ? "primary-btn" : "secondary-btn"}
      aria-pressed={item===view} onClick={() => setView(item)}>{item}</button>)}</nav>
    {(view===views[0] || view===views[1]) && <form onSubmit={event => { event.preventDefault(); load(); }}>
      <fieldset className="purchase-fields" disabled={busy}>
        {view===views[0] && <label><T>{"From"}</T><input type="date" value={filters.start} max={filters.end || undefined}
          onChange={event => setFilters({...filters,start:event.target.value})} /></label>}
        <label><T>{"Through"}</T><input type="date" value={filters.end} min={view===views[0] ? filters.start || undefined : undefined}
          onChange={event => setFilters({...filters,end:event.target.value})} /></label>
        <button className="secondary-btn"><T>{"Apply Dates"}</T></button>
      </fieldset>
    </form>}
    {error && <p role="alert"><T>{error}</T> <button className="secondary-btn" onClick={() => load()}><T>{"Retry"}</T></button></p>}
    {busy && <p role="status"><T>{"Working..."}</T></p>}
    {notice && <p role="status"><T>{notice}</T></p>}
    {view===views[0] && result?.lines && <>
      <h2><T>{"Profit and Loss"}</T></h2>
      <p><T>{"Revenue "}</T>{price(result.revenue)}<T>{" / Cost of goods sold "}</T>{price(result.cost_of_goods)}<T>{" / Gross profit "}</T>{price(result.gross_profit)}</p>
      <p><T>{"Posted operating expenses "}</T>{price(result.operating_expenses)}<T>{" / Recorded profit or loss "}</T>{price(result.net)}</p>
      <p><T>{"Includes posted activity since accounting began."}</T></p>
      <ul>{result.lines.map(row => <li key={row.code}>{row.name} · {price(row.category==="REVENUE" ? -BigInt(row.balance) : row.balance)}</li>)}</ul>
    </>}
    {view===views[1] && result?.accounts && <div className="purchase-table">
      <h2><T>{"Trial Balance · "}</T>{result.branch}</h2>
      <table><thead><tr><th><T>{"Account"}</T></th><th><T>{"Debit"}</T></th><th><T>{"Credit"}</T></th></tr></thead>
        <tbody>{result.accounts.map(row => <tr key={row.id}><td>{row.name}{row.opening_status && <small><T>{" ? Opening "}</T>{readable(row.opening_status)}</small>}</td><td>{price(row.debit)}</td><td>{price(row.credit)}</td></tr>)}</tbody>
        <tfoot><tr><th><T>{"Total"}</T></th><td>{price(result.debit)}</td><td>{price(result.credit)}</td></tr></tfoot></table>
    </div>}
    {view===views[2] && result?.records && <>
      <h2><T>{"General Ledger"}</T></h2>
      {result.records.map(row => <article key={row.id}><h3>{row.business_date} · {row.description}</h3>
        <p>{row.reference_type.replaceAll("_"," ")} · {row.reference_id}</p>
        <ul>{row.lines.map(line => <li key={line.code}>{line.name} · <T>{line.amount>0 ? "Debit" : "Credit"}</T> {price(line.amount.startsWith("-") ? line.amount.slice(1) : line.amount)}</li>)}</ul>
      </article>)}
      {result.next_before_id && <button className="secondary-btn" disabled={busy} onClick={() => load(result.next_before_id)}><T>{"Older Entries"}</T></button>}
    </>}
    {view===views[3] && Array.isArray(result) && <><h2><T>{"Chart of Accounts"}</T></h2>
      {Object.entries(sections).map(([key,title]) => <section key={key}>
        <h3><T>{title}</T></h3><ul>{result.filter(row => row.section===key).map(row => <li key={row.id}>{row.name}</li>)}</ul>
      </section>)}
    </>}
    {view===views[4] && result?.accounts && <>
      <h2><T>{"Opening Balances / "}</T>{result.branch}</h2>
      <p><T>{"Enter confirmed opening amounts only. Leave unknown accounts unverified. Approving an existing estimate creates no new journal."}</T></p>
      <div className="purchase-table"><table><thead><tr><th><T>{"Account"}</T></th><th><T>{"Opening amount"}</T></th><th><T>{"Status"}</T></th><th><T>{"Action"}</T></th></tr></thead>
        <tbody>{result.accounts.map(row => <tr key={row.code}>
          <td>{row.name}</td><td>{row.approval ? price(row.approval.amount) : row.estimate===null ? "Unknown" : price(row.estimate)}</td>
          <td>{readable(row.status)}{row.approval && " / " + row.approval.effective_date}</td>
          <td>{!row.approval && <button type="button" className="secondary-btn" disabled={busy} onClick={() => chooseOpening(row)}>
            <T>{row.estimate===null ? "Record Opening" : "Verify Opening"}</T></button>}</td>
        </tr>)}</tbody></table></div>
      {opening && <form onSubmit={approve}>
        <fieldset className="purchase-fields" disabled={busy}>
          <legend>{result.accounts.find(row => row.code===opening.account_code)?.name}</legend>
          <label><T>{"Amount (PKR)"}</T><input required inputMode="decimal" pattern="[0-9]+([.][0-9]{1,2})?" value={opening.amount}
            onChange={event => setOpening({...opening,amount:event.target.value})} /></label>
          <label><T>{"Effective date (Pakistan)"}</T><input type="date" required max={result.today} value={opening.effective_date}
            onChange={event => setOpening({...opening,effective_date:event.target.value})} /></label>
          <label><T>{"Reason and source"}</T><input required maxLength={300} value={opening.reason}
            onChange={event => setOpening({...opening,reason:event.target.value})} /></label>
          <button className="primary-btn"><T>{"Approve Opening Balance"}</T></button>
          <button type="button" className="secondary-btn" onClick={() => setOpening(null)}><T>{"Cancel"}</T></button>
        </fieldset>
      </form>}
    </>}
    {view===views[5] && result?.opening_accounts && <>
      <h2><T>{"Migration Reconciliation / "}</T>{result.branch}</h2>
      {result.migration ? <>
        <p><T>{"Captured "}</T>{result.captured_at}<T>{" UTC. Existing journals "}</T>{result.migration.existing_journals}<T>{". New transaction journals created by migration "}</T>{result.migration.new_transaction_journals}.</p>
        <p><T>{"Inventory carrying value "}</T>{price(result.migration.inventory_carrying)}<T>{" / Ledger "}</T>{price(result.migration.inventory_ledger)}<T>{" / Difference "}</T>{price(result.migration.inventory_difference)}</p>
        <ul>{result.migration.comparisons?.filter(row => row.account!=="INVENTORY").map(row => <li key={row.account}>
          {readable(row.account)}<T>{" difference "}</T>{price(row.difference)}</li>)}</ul>
        <p><T>{"Preserved stock movements "}</T>{Object.values(result.migration.preserved_stock_movements).reduce((total,count) => total+count,0)}.</p>
        <div className="purchase-table"><table><thead><tr><th><T>{"Source"}</T></th><th><T>{"Preserved"}</T></th><th><T>{"Originally posted"}</T></th><th><T>{"Missing journal review"}</T></th><th><T>{"Excluded"}</T></th></tr></thead>
          <tbody>{Object.entries(result.migration.source_counts).map(([kind,count]) => <tr key={kind}>
            <td>{readable(kind)}</td><td>{count.preserved}</td><td>{count.posted}</td><td>{count.review}</td><td>{count.excluded}</td>
          </tr>)}</tbody></table></div>
        {result.migration.posted_sources?.length>0 && <details><summary><T>{"Source transactions linked to journals"}</T></summary>
          <ul>{result.migration.posted_sources.map(item => <li key={item.type+item.id}>
            {readable(item.type)} {item.id}<T>{" / Journal "}</T>{item.journal_id}</li>)}</ul></details>}
        <h3><T>{"Existing cutover journal"}</T></h3>
        {result.migration.cutover_journal.length ? <ul>{result.migration.cutover_journal.map(item => <li key={item.code}>
          {readable(item.code)} / {price(item.amount)}<T>{" / Journal "}</T>{item.entry_id} / {item.business_date}</li>)}</ul> : <p><T>{"No aggregate cutover journal for this branch."}</T></p>}
        {result.migration.review.length>0 && <ul>{result.migration.review.map(item => <li key={item.type+item.id}>
          {readable(item.type)} {item.id} / {item.reason}</li>)}</ul>}
      </> : <p><T>{"No migration snapshot for this branch."}</T></p>}
      <h3><T>{"Opening balances requiring review"}</T></h3>
      <ul>{result.opening_accounts.filter(row => !row.approval).map(row => <li key={row.code}>
        {row.name} / <T>{row.estimate===null ? "Unknown" : "Estimated " + price(row.estimate)}</T></li>)}</ul>
      {result.funds_methods_without_accounts.length>0 && <p><T>{"Funds account types awaiting configuration "}</T>{result.funds_methods_without_accounts.map(readable).join(", ")}.</p>}
    </>}
  </section>;
}
