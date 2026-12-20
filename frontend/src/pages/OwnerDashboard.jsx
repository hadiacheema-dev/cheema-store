// text-localized
import {T} from "../ui/Language";
import { useEffect, useState } from "react";
import { Link, useLocation, useNavigate, useOutletContext } from "react-router-dom";
import AttentionCenter from "./AttentionCenter";
import OwnerOverview from "./OwnerOverview";
import OverviewTrend from "./OverviewTrend";
import { Bar, BarChart, CartesianGrid, Legend, ResponsiveContainer, Tooltip, XAxis, YAxis } from "recharts";
import { business } from "../business";
import api from "../services/api";
import "./Purchases.css";
import "./OwnerDashboard.css";

const periods = {today:"Today", yesterday:"Yesterday", week:"This week", month:"This month",
  "previous-month":"Previous month", year:"This year", custom:"Custom date range"};
const profit = {recognized_revenue:"Recognized sales revenue", cogs:"Cost of goods sold", gross_profit:"Gross profit",
  operating_expenses:"Operating expenses", salary_expense:"Accrued salary expense", production_expense:"Production and grinding expense in COGS",
  production_output_cost:"Completed production cost", net_profit:"Net profit or loss"};
const balances = {funds:"Recorded funds balances", inventory_carrying:"Inventory carrying value", receivables:"Customer receivables",
  supplier_liabilities:"Supplier payables", outstanding_salaries:"Outstanding salaries", customer_deposits:"Customer deposits", funds_in_transit:"Funds in transit",
  interbranch_inventory_in_transit:"Inter-branch inventory in transit", interbranch_funds_in_transit:"Inter-branch funds in transit"};
const flows = {merchandise:"Merchandise sales", grinding:"Grinding service revenue", confirmed_receipts:"Confirmed customer receipts",
  cash_receipts:"Cash receipts", digital_receipts:"Digital receipts", credit_sales:"Credit sales (unpaid portion)"};
const series = {merchandise:"Merchandise", grinding:"Grinding", cash_receipts:"Cash receipts", digital_receipts:"Digital receipts", credit_sales:"Credit sales"};
const branchSeries = {recognized_revenue:"Sales", net_profit:"Net profit or loss", operating_expenses:"Operating expenses"};
const branchColumns = {...branchSeries, inventory_carrying:balances.inventory_carrying, cash:"Recorded cash", funds:balances.funds,
  receivables:balances.receivables, supplier_liabilities:balances.supplier_liabilities};
const colors = ["#1f6fb5", "#263b50", "#427fab", "#be7b24", "#8072a1"];
const localMoney = new Intl.NumberFormat("en-PK", {style:"currency", currency:"PKR", currencyDisplay:"code",minimumFractionDigits:2,maximumFractionDigits:2});
const compact = new Intl.NumberFormat("en-PK", {notation:"compact", maximumFractionDigits:1});
const localDate = new Intl.DateTimeFormat("en-CA", {timeZone:"Asia/Karachi"});
const initialFilters = {period:"today", branch:"current", start:"", end:""};

function money(value) {
  if (value == null) return "Unavailable";
  const exact = BigInt(value);
  const digits = (exact < 0n ? -exact : exact).toString().padStart(3, "0");
  return localMoney.format(`${exact < 0n ? "-" : ""}${digits.slice(0,-2)}.${digits.slice(-2)}`);
}

function quantity(value) {
  const digits = value.padStart(7, "0");
  const decimals = digits.slice(-6).replace(/0+$/, "");
  return digits.slice(0, -6) + (decimals ? `.${decimals}` : "");
}

function requestParams(filters, snapshot) {
  const dates = snapshot ? {period:"custom", start:snapshot.start, end:snapshot.end} :
    {period:filters.period, ...(filters.period === "custom" && {start:filters.start, end:filters.end})};
  if (filters.branch === "all") return {...dates, consolidated:true};
  const branch = snapshot?.branches[0]?.id ?? filters.branch;
  return {...dates, branch_id:branch === "current" ? undefined : branch};
}

function Metrics({labels, summary, previous}) {
  return <dl className="owner-metrics">{Object.entries(labels).map(([key, label]) => <div key={key}>
    <dt><T>{label}</T></dt><dd>{money(summary[key])}</dd>
    {previous && <dd className="owner-previous"><T>{"Previous "}</T>{money(previous[key])}</dd>}
  </div>)}</dl>;
}

function MoneyTable({caption, label, field, rows, columns}) {
  if (!rows.length) return <p><T>{"No matching records."}</T></p>;
  return <div className="purchase-table"><table>
    <caption className="owner-visually-hidden">{caption}</caption>
    <thead><tr><th scope="col"><T>{label}</T></th>{Object.entries(columns).map(([key, title]) => <th scope="col" key={key}><T>{title}</T></th>)}</tr></thead>
    <tbody>{rows.map(row => <tr key={row.id ?? row[field]}><th scope="row">{row[field]}</th>
      {Object.keys(columns).map(key => <td key={key}>{money(row[key])}</td>)}</tr>)}</tbody>
  </table></div>;
}

function PerformanceChart({rows, labelKey, labels}) {
  const data = rows.map(row => ({...row, exact:row, ...Object.fromEntries(Object.keys(labels).map(key => [key, Number(row[key]) / 100]))}));
  return <div className="owner-chart">
    <ResponsiveContainer width="100%" height={290}>
      <BarChart data={data} accessibilityLayer margin={{top:8,right:10,left:0,bottom:4}}>
        <CartesianGrid vertical={false} stroke="#dce7e6" />
        <XAxis dataKey={labelKey} tick={{fontSize:11}} minTickGap={20} />
        <YAxis tickFormatter={value => compact.format(value)} width={55} />
        <Tooltip formatter={(_value, name, item) => [money(item.payload.exact[item.dataKey]), name]} />
        <Legend />
        {Object.entries(labels).map(([key, title], index) => <Bar key={key} dataKey={key} name={title}
          fill={colors[index]} isAnimationActive={false} />)}
      </BarChart>
    </ResponsiveContainer>
  </div>;
}

function ProductRankings({products}) {
  const [ranking, setRanking] = useState("quantity_micro");
  const [unit, setUnit] = useState("");
  const units = [...new Set(products.map(item => item.unit))].sort();
  const currentUnit = units.includes(unit) ? unit : units[0];
  const ranked = products.filter(item => ranking === "quantity_micro" ? item.unit === currentUnit : item[ranking] != null)
    .sort((left, right) => BigInt(left[ranking]) === BigInt(right[ranking]) ? left.product.localeCompare(right.product) :
      BigInt(left[ranking]) < BigInt(right[ranking]) ? 1 : -1);
  return <details className="panel owner-section">
    <summary><T>{"Product rankings"}</T></summary>
    <div className="owner-inline-controls">
      <label><T>{"Rank by"}</T><select value={ranking} onChange={event => setRanking(event.target.value)}>
        <option value="quantity_micro"><T>{"Best-selling by quantity"}</T></option><option value="revenue"><T>{"Highest revenue"}</T></option>
        <option value="gross_profit"><T>{"Highest gross profit"}</T></option>
      </select></label>
      {ranking === "quantity_micro" && units.length > 1 && <label><T>{"Selling unit"}</T><select value={currentUnit}
        onChange={event => setUnit(event.target.value)}>{units.map(value => <option key={value} value={value}><T>{value}</T></option>)}</select></label>}
    </div>
    {ranked.length ? <div className="purchase-table"><table>
      <thead><tr><th><T>{"Product"}</T></th><th><T>{"Quantity"}</T></th><th><T>{"Sales revenue"}</T></th><th title="Before refunds, using recorded fulfillment cost"><T>{"Gross profit before refunds"}</T></th></tr></thead>
      <tbody>{ranked.slice(0,10).map(row => <tr key={`${row.product_id}-${row.unit}`}>
        <th scope="row">{row.product}</th><td>{quantity(row.quantity_micro)} {row.unit}</td><td>{money(row.revenue)}</td>
        <td>{money(row.gross_profit)}</td>
      </tr>)}</tbody>
    </table></div> : <p><T>{products.length ? "Recorded fulfillment costs are unavailable for these products." : "No fulfilled merchandise sales in this period."}</T></p>}
  </details>;
}

function OperationsTable({rows, section}) {
  const values = rows.filter(row => row.section === section);
  return values.length ? <div className="purchase-table"><table>
    <thead><tr><th><T>{"Branch"}</T></th><th><T>{"Metric"}</T></th><th><T>{"Value"}</T></th></tr></thead>
    <tbody>{values.map(row => <tr key={`${row.branch}-${row.metric}`}>
      <td>{row.branch}</td><th scope="row">{row.metric}</th>
      <td><T>{row.value == null ? "Current stock only" : row.unit === "paisa" ? money(row.value) :
        row.unit === "grams" ? `${Number(row.value) / 1000} kg` : row.value}</T></td>
    </tr>)}</tbody>
  </table></div> : <p><T>{"No stock movements in this period."}</T></p>;
}

export default function OwnerDashboard() {
  const {branches} = useOutletContext();
  const location = useLocation();
  const navigate = useNavigate();
  const saved = location.state?.ownerFilters;
  const [form, setForm] = useState(saved || initialFilters);
  const [applied, setApplied] = useState(saved || initialFilters);
  const [data, setData] = useState(null);
  const [error, setError] = useState("");
  const [exporting, setExporting] = useState(false);
  const [grain, setGrain] = useState("daily");
  const [trendType, setTrendType] = useState("sales");
  const [today] = useState(()=>localDate.format(new Date()));

  useEffect(() => {
    const controller = new AbortController();
    api.get("/owner-dashboard", {params:requestParams(applied), signal:controller.signal, timeout:30000})
      .then(response => { if (!controller.signal.aborted) setData(response.data); })
      .catch(failure => {
        if (!controller.signal.aborted) setError(failure.response?.data?.error?.message || "Unable to load the dashboard. Check the local connection.");
      });
    return () => controller.abort();
  }, [applied]);
  useEffect(()=>{
    if(data && new URLSearchParams(location.search).get("report")==="branches"){
      document.getElementById("branch-performance")?.scrollIntoView({block:"start"});
    }
  },[data,location.search]);

  function apply(event) {
    event.preventDefault();
    setData(null);
    setError("");
    setApplied({...form});
    navigate(".", {replace:true, state:{ownerFilters:form}});
  }

  async function download() {
    setExporting(true);
    setError("");
    try {
      const result = await api.get("/owner-dashboard", {params:{...requestParams(applied,data),export:"csv"}, responseType:"blob", timeout:30000});
      const url = URL.createObjectURL(result.data);
      const link = document.createElement("a");
      link.href = url;
      link.download = `owner-dashboard-${data.end}.csv`;
      link.click();
      setTimeout(() => URL.revokeObjectURL(url), 1000);
    } catch {
      setError("Unable to export the dashboard. Check the local connection and try again.");
    } finally {
      setExporting(false);
    }
  }

  const change = event => setForm({...form, [event.target.name]:event.target.value});
  const trendLabels = trendType === "sales" ? {merchandise:series.merchandise, grinding:series.grinding} :
    {cash_receipts:series.cash_receipts, digital_receipts:series.digital_receipts, credit_sales:series.credit_sales};
  return <div className="owner-dashboard purchase-page">
    <header className="owner-heading">
      <div><p>{business.name}</p><h1><T>{"Owner dashboard "}</T><small lang="ur" dir="rtl">کاروباری جائزہ</small></h1></div>
      <Link className="secondary-btn" to="/financial-reports"><T>{"Financial reports"}</T></Link>
      <Link className="secondary-btn" to="/backup-recovery"><T>{"Backup and recovery / بیک اپ"}</T></Link>
    </header>
    <section className="panel owner-filters" aria-label="Dashboard filters">
      <form onSubmit={apply}><fieldset className="purchase-fields" disabled={exporting}>
        <label><T>{"Branch"}</T><select name="branch" value={form.branch} onChange={change}>
          <option value="current"><T>{"Selected branch"}</T></option>{branches.map(branch => <option key={branch.id} value={branch.id}>{branch.name}</option>)}
          <option value="all"><T>{"All authorized branches"}</T></option>
        </select></label>
        <label><T>{"Period"}</T><select name="period" value={form.period} onChange={change}>
          {Object.entries(periods).map(([key, value]) => <option key={key} value={key}><T>{value}</T></option>)}
        </select></label>
        {form.period === "custom" && <>
          <label><T>{"From"}</T><input name="start" type="date" value={form.start} max={form.end || today} onChange={change} required /></label>
          <label><T>{"Through"}</T><input name="end" type="date" value={form.end} min={form.start || undefined} max={today} onChange={change} required /></label>
        </>}
        <button className="primary-btn"><T>{"Apply filters"}</T></button>
      </fieldset></form>
      <p><T>{"Consolidation covers this database. Separate offline databases are not synchronized."}</T></p>
    </section>
    {error && <p role="alert" className="error"><T>{error}</T></p>}
    {!data && !error && <p role="status"><T>{"Loading dashboard…"}</T></p>}
    {data && <>
      <div className="owner-period">
        <div><strong>{data.branches.map(branch => branch.name).join(" · ")}</strong>
          <p>{data.start}<T>{" through "}</T>{data.end}<T>{" · Pakistan business dates"}</T></p></div>
        <button className="secondary-btn" disabled={exporting} onClick={download}><T>{exporting ? "Exporting…" : "Export CSV"}</T></button>
      </div>
      <OwnerOverview summary={data.summary} money={money}/>
      <AttentionCenter data={data} today={today} money={money}>
        <OperationsTable rows={data.operations} section="Attention" />
      </AttentionCenter>
      <OverviewTrend data={data} money={money}/>
      <details className="panel owner-section">
        <summary><T>{"Reporting center"}</T></summary>
        <div className="owner-inline-controls">
          {Object.entries({"profit-loss":"Profit and loss", "balance-sheet":"Balance sheet", inventory:"Inventory valuation",
            "supplier-payables":"Supplier payables", reconciliation:"Reconciliation", "funds-movement":"Funds movement"}).map(([report,label]) =>
            <Link className="secondary-btn" key={report} to={`/financial-reports?${new URLSearchParams({report,start:data.start,
              end:data.end,branch:applied.branch === "all" ? "all" : data.branches[0].id})}`}><T>{label}</T></Link>)}
        </div>
      </details>
      <details className="panel owner-section">
        <summary><T>{"Profit and costs"}</T></summary>
        <Metrics labels={profit} summary={data.summary} previous={data.previous.summary} />
        <p className="owner-note"><T>{data.previous.summary ? `Previous equivalent period ${data.previous.start} through ${data.previous.end}.` :
          "No posted activity in the previous equivalent period."}</T><T>{" Salary expense forms part of operating expenses. Production expense is included in COGS. Completed batch cost can enter inventory."}</T></p>
      </details>
      <details className="panel owner-section">
        <summary><T>{"Recorded funds and obligations "}</T><small><T>{"as of "}</T>{data.end}</small></summary>
        <Metrics labels={balances} summary={data.summary} previous={data.previous.summary} />
        <div className="owner-funds">{Object.entries({cash:"Cash",jazzcash:"JazzCash",easypaisa:"EasyPaisa",bank:"Bank"}).map(([key, label]) =>
          <span key={key}><T>{label}</T> <strong>{money(data.summary[key])}</strong></span>)}</div>
        <p className="owner-note"><T>{"Recorded funds are ledger balances. Profit also includes non-cash activity such as credit sales and accrued expenses."}</T></p>
      </details>
      <details id="branch-performance" className="panel owner-section" open={new URLSearchParams(location.search).get("report")==="branches"}>
        <summary><T>{"Branch performance"}</T></summary>
        {data.branch_rows.length > 1 && <PerformanceChart rows={data.branch_rows} labelKey="name" labels={branchSeries} />}
        <MoneyTable caption="Branch performance" label="Branch" field="name" rows={data.branch_rows} columns={branchColumns} />
        <h3><T>{"Daily closing on "}</T>{data.end}</h3><ul className="owner-registers">{data.branch_rows.map(branch => <li key={branch.id}>
          <strong>{branch.name}</strong> <span><T>{branch.registers.length ? branch.registers.map(register =>
            `${register.name} · ${register.state.toLowerCase().replaceAll("_"," ")}`).join(" / ") : "No register session recorded"}</T></span>
        </li>)}</ul>
        <Link to="/closing"><T>{"Open Daily Closing"}</T></Link>
      </details>
      <details className="panel owner-section">
        <summary><T>{"Sales and customer receipts"}</T></summary>
        <Metrics labels={flows} summary={data.summary} previous={data.previous.summary} />
        <div className="owner-inline-controls">
          <label><T>{"Group trend"}</T><select value={grain} onChange={event => setGrain(event.target.value)}>
            <option value="daily"><T>{"Daily"}</T></option><option value="weekly"><T>{"Weekly"}</T></option><option value="monthly"><T>{"Monthly"}</T></option>
          </select></label>
          <label><T>{"Chart"}</T><select value={trendType} onChange={event => setTrendType(event.target.value)}>
            <option value="sales"><T>{"Recognized sales"}</T></option><option value="receipts"><T>{"Receipts and credit"}</T></option>
          </select></label>
        </div>
        <PerformanceChart rows={data.trend[grain]} labelKey="date" labels={trendLabels} />
        <details><summary><T>{"View trend data"}</T></summary><MoneyTable caption="Sales trend" label="Period starting" field="date"
          rows={data.trend[grain]} columns={trendLabels} /></details>
      </details>
      <div className="owner-sales-detail">
        <ProductRankings products={data.products} />
        <details className="panel owner-section"><summary><T>{"Sales by category"}</T></summary>
          <MoneyTable caption="Sales by category" label="Category" field="category" rows={data.categories} columns={{revenue:"Sales revenue"}} />
          <p className="owner-note"><T>{"Grouped by current catalogue category."}</T></p>
        </details>
      </div>
      {["Inventory", "Payroll", "Production"].map(section => <details className="panel owner-section" key={section}>
        <summary>{section}<T>{" analytics"}</T></summary>
        <OperationsTable rows={data.operations} section={section} />
        {section === "Production" && <p className="owner-note"><T>{"Input, output, and loss show recorded production activity. Corrections are counted separately."}</T></p>}
      </details>)}
    </>}
  </div>;
}
