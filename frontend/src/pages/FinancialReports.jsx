// text-localized
import {T} from "../ui/Language";
import { useEffect, useState } from "react";
import { useOutletContext, useSearchParams } from "react-router-dom";
import api from "../services/api";
import { business } from "../business";
import "./Purchases.css";
import "./FinancialReports.css";

const reports = {
  overview:"Financial Overview","profit-loss":"Profit and Loss Statement","balance-sheet":"Balance Sheet",
  "trial-balance":"Trial Balance",ledger:"General Ledger","funds-movement":"Cash and Funds Movement",
  inventory:"Inventory Valuation","supplier-payables":"Supplier Payable Summary","customer-deposits":"Customer Deposit Summary",
  "outstanding-payments":"Outstanding Payment Summary",reconciliation:"Financial Reconciliation"
};
const moneyColumns = new Set(["amount","balance","opening","movement","closing","debit","credit","total","confirmed","pending",
  "outstanding","pending_refund","carrying_value","purchases","adjustments","payable","expected","posted","difference"]);
const label = value => value.toLowerCase().replaceAll("_"," ").replace(/^./, c => c.toUpperCase());
const format = new Intl.NumberFormat("en-PK",{style:"currency",currency:"PKR",currencyDisplay:"code",minimumFractionDigits:2,maximumFractionDigits:2});
function money(value) {
  if(value==null)return "Unavailable";
  const amount = BigInt(value ?? 0);
  const abs = (amount<0n ? -amount : amount).toString().padStart(3,"0");
  return format.format((amount<0n ? "-" : "")+abs.slice(0,-2)+"."+abs.slice(-2));
}
function cell(key,value) {
  if (value==null) return "Unavailable";
  if (moneyColumns.has(key)) return money(value);
  if (key==="quantity") {
    const number = BigInt(value).toString().padStart(4,"0");
    return (number.slice(0,-3)+"."+number.slice(-3)).replace(/\.?0+$/,"");
  }
  if (key==="section") return label(value);
  return value;
}
const highlights = {
  recognized_revenue:"Recognized sales revenue",cogs:"Cost of goods sold",gross_profit:"Gross profit",
  operating_expenses:"Recorded operating expenses",net_profit:"Provisional net profit or loss",
  confirmed_receipts:"Confirmed customer receipts",outstanding_payments:"Outstanding customer payments",
  pending_digital:"Pending digital payments",pending_refunds:"Pending refunds",supplier_liabilities:"Supplier liabilities",
  customer_deposits:"Customer deposits",funds_in_transit:"Funds in transit",inventory_carrying:"Inventory carrying value",
  interbranch_inventory_in_transit:"Inter-branch inventory in transit",interbranch_funds_in_transit:"Inter-branch funds in transit",
  salary_expense:"Posted salary expense",outstanding_salaries:"Outstanding salaries",employee_advances:"Employee advances",
  cash:"Recorded cash",jazzcash:"Recorded JazzCash",easypaisa:"Recorded EasyPaisa",bank:"Recorded bank"
};
const breakdown = [
  ["merchandise","Merchandise revenue"],["grinding","Grinding revenue"],["sales_refunds","Recognized sales refunds"],
  ["cogs","Cost of goods sold"],["operating_expenses","Recorded operating expenses"]
];

function Overview({summary}) {
  const magnitude = value => value<0n ? -value : value;
  const max = breakdown.reduce((largest,[key]) => {
    const value = magnitude(BigInt(summary[key] ?? 0));
    return value>largest ? value : largest;
  },1n);
  return <>
    <dl className="financial-cards">{Object.entries(highlights).filter(([key])=>["recognized_revenue","gross_profit","operating_expenses","net_profit"].includes(key)).map(([key,title]) => <div key={key}>
      <dt><T>{title}</T></dt><dd>{money(summary[key])}</dd>
    </div>)}</dl>
    <details><summary><T>{"Detailed figures"}</T></summary><dl className="financial-cards">{Object.entries(highlights).filter(([key])=>!["recognized_revenue","gross_profit","operating_expenses","net_profit"].includes(key)).map(([key,title])=><div key={key}><dt><T>{title}</T></dt><dd>{money(summary[key])}</dd></div>)}</dl></details>
    <section className="financial-chart">
      <h3><T>{"Period revenue and costs"}</T></h3>
      {breakdown.map(([key,title]) => {
        const size = Number(magnitude(BigInt(summary[key] ?? 0))*1000n/max)/10;
        return <div key={key}><span><T>{title}</T></span><span>{money(summary[key])}</span>
          <div className="financial-track" aria-hidden="true"><i style={{width:size+"%"}} /></div>
        </div>;
      })}
    </section>
  </>;
}

function ReportTable({section}) {
  return <section>
    <h3><T>{section.title}</T></h3>
    {!section.rows.length ? <p><T>{"No matching records."}</T></p> : <div className="purchase-table">
      <table><thead><tr>{section.columns.map(key => <th key={key}><T>{label(key)}</T></th>)}</tr></thead>
        <tbody>{section.rows.map((row,index) => <tr key={index}>{section.columns.map(key =>
          <td key={key} className={key==="difference" && row[key]!=null && row[key]!=="0" ? "financial-variance" : undefined}>
            {cell(key,row[key])}
          </td>)}</tr>)}</tbody>
      </table>
    </div>}
  </section>;
}

export default function FinancialReports() {
  const employee = useOutletContext();
  const [query] = useSearchParams();
  const allowed = employee.permissions.includes("financial_reports");
  const [form,setForm] = useState(() => ({
    report:Object.hasOwn(reports, query.get("report")) ? query.get("report") : "overview",
    period:query.has("start") && query.has("end") ? "custom" : ["daily","weekly","monthly","yearly","custom"].includes(query.get("period")) ? query.get("period") : "monthly", start:query.get("start") || "", end:query.get("end") || "",
    branch:query.get("branch") || String(api.defaults.headers.common["X-Branch-Id"] || employee.branches[0]?.id || "")
  }));
  const [applied,setApplied] = useState(form);
  const [data,setData] = useState(null);
  const [loading,setLoading] = useState(false);
  const [exporting,setExporting] = useState(false);
  const [error,setError] = useState("");
  const [reload,setReload] = useState(0);
  function parameters(filters) {
    return {period:filters.period,
      start:filters.period==="custom" ? filters.start || undefined : undefined,end:filters.end || undefined,
      consolidated:filters.branch==="all" || undefined,branch_id:filters.branch==="all" ? undefined : filters.branch};
  }
  useEffect(() => {
    if (!allowed) return;
    const controller = new AbortController();
    setLoading(true); setData(null); setError("");
    api.get("/financial-reports/"+applied.report,{params:parameters(applied),signal:controller.signal,timeout:30000})
      .then(response => { if (!controller.signal.aborted) setData(response.data); })
      .catch(failure => { if (!controller.signal.aborted) setError(failure.response?.data?.error?.message || "Unable to load the local report."); })
      .finally(() => { if (!controller.signal.aborted) setLoading(false); });
    return () => controller.abort();
  },[allowed,applied,reload]);

  async function download() {
    if (!data || exporting) return;
    setExporting(true); setError("");
    try {
      const {data:blob} = await api.get("/financial-reports/"+applied.report,{
        params:{...parameters(applied),period:"custom",start:data.start,end:data.end,export:"csv"},responseType:"blob",timeout:30000});
      const url = URL.createObjectURL(blob);
      const link = document.createElement("a");
      link.href=url; link.download=applied.report+"-"+data.end+".csv"; link.click();
      setTimeout(() => URL.revokeObjectURL(url), 1000);
    } catch { setError("Unable to export the report. Check your session and local connection."); }
    finally { setExporting(false); }
  }

  if (!allowed) return <section className="panel"><h1><T>{"Financial Overview"}</T></h1><p><T>{"Financial reports require an explicit permission."}</T></p></section>;
  const change = (key,value) => setForm({...form,[key]:value});
  return <div className="financial-reports purchase-page">
    <section className="panel financial-controls">
      <h1><T>{"Financial Overview "}</T><small lang="ur" dir="rtl">مالی جائزہ</small></h1>
      <form onSubmit={event => { event.preventDefault(); setApplied({...form}); }}>
        <fieldset className="purchase-fields">
          <label><T>{"Report"}</T><select value={form.report} onChange={event => change("report",event.target.value)}>
            <optgroup label="Everyday reports">{Object.entries(reports).filter(([key])=>!["trial-balance","ledger","reconciliation"].includes(key)).map(([key,title])=><option key={key} value={key}><T>{title}</T></option>)}</optgroup>
            <optgroup label="Advanced reports">{["trial-balance","ledger","reconciliation"].map(key=><option key={key} value={key}><T>{reports[key]}</T></option>)}</optgroup>
          </select></label>
          <label><T>{"Branch"}</T><select value={form.branch} onChange={event => change("branch",event.target.value)}>
            {employee.branches.map(item => <option key={item.id} value={item.id}>{item.name}</option>)}
            <option value="all"><T>{"Consolidated · connected database"}</T></option>
          </select></label>
          <label><T>{"Period"}</T><select value={form.period} onChange={event => change("period",event.target.value)}>
            {["daily","weekly","monthly","yearly","custom"].map(value => <option key={value} value={value}><T>{label(value)}</T></option>)}
          </select></label>
          {form.period==="custom" && <label><T>{"From"}</T><input type="date" required max={form.end || undefined} value={form.start}
            onChange={event => change("start",event.target.value)} /></label>}
          <label><T>{"Through (Pakistan)"}</T><input type="date" min={form.period==="custom" ? form.start || undefined : undefined} value={form.end}
            onChange={event => change("end",event.target.value)} /></label>
          <button className="primary-btn"><T>{"View Report"}</T></button>
        </fieldset>
      </form>
      {error && <p role="alert" className="error"><T>{error}</T> <button className="secondary-btn" onClick={() => setReload(value => value+1)}><T>{"Retry"}</T></button></p>}
      {loading && <p role="status"><T>{"Loading report…"}</T></p>}
      {data && <div className="financial-buttons">
        <button className="secondary-btn" onClick={() => window.print()}><T>{"Print Report"}</T></button>
        <button className="secondary-btn" disabled={exporting} onClick={download}><T>{exporting ? "Exporting…" : "Export CSV"}</T></button>
        {data.report==="overview" && <button className="secondary-btn" onClick={() => {
          const next = {...applied,report:"reconciliation"}; setForm(next); setApplied(next);
        }}><T>{"View Reconciliation"}</T></button>}
      </div>}
    </section>
    {data && <section className="panel financial-document">
      <header><p>{business.name} <small lang="ur" dir="rtl">{business.nameUrdu}</small></p>
        <h2><T>{data.title}</T></h2>
        <p>{data.start}<T>{" through "}</T>{data.end}<T>{" (Pakistan) · "}</T>{data.branches.map(branch => branch.name).join(", ")}</p>
      </header>
      {data.report==="overview" ? <Overview summary={data.summary} /> :
        data.tables.map(section => <ReportTable key={section.title} section={section} />)}
      <details className="financial-completeness">
        <summary><T>{"Accounting completeness "}</T><small lang="ur" dir="rtl">حسابات کی تکمیل</small></summary>
        <ul>{data.completeness.map(item => <li key={item.branch+item.explanation}>{item.branch} · <T>{item.explanation}</T></li>)}</ul>
        {data.notes.map(note => <p key={note}><T>{note}</T></p>)}
      </details>
    </section>}
  </div>;
}
