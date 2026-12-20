// text-localized
import {T,LanguageSelect} from "../ui/Language";
import { useCallback, useEffect, useMemo, useState } from "react";
import centralOwnerApi from "../services/centralOwnerApi";
import TrainingIndicator from "../components/TrainingIndicator";
import { business } from "../business";
import CentralBackupPanel from "./CentralBackupPanel";
import "./CentralOwnerDashboard.css";

const periods = {
  today: "Today / آج",
  yesterday: "Yesterday / کل",
  week: "This week / اس ہفتے",
  month: "This month / اس ماہ",
  custom: "Custom dates / مخصوص تاریخیں",
};

const financialCards = [
  ["total_sales", "Total sales / کل فروخت", true],
  ["merchandise_sales", "Merchandise / اشیاء کی فروخت", true],
  ["chakki_service_revenue", "Chakki service revenue / چکی آمدن", true],
  ["cogs", "Cost of goods sold / فروخت شدہ مال کی لاگت", true],
  ["gross_profit", "Gross profit / مجموعی منافع", true],
  ["operating_expenses", "Operating expenses / کاروباری اخراجات", true],
  ["salary_expense", "Salary expense / تنخواہ اخراجات", true],
  ["net_profit", "Net profit or loss / خالص منافع یا نقصان", true],
  ["confirmed_cash_receipts", "Confirmed cash receipts / تصدیق شدہ نقد وصولی", true],
  ["confirmed_jazzcash_receipts", "Confirmed JazzCash receipts / جاز کیش وصولی", true],
  ["confirmed_easypaisa_receipts", "Confirmed EasyPaisa receipts / ایزی پیسہ وصولی", true],
  ["confirmed_bank_receipts", "Confirmed bank receipts / بینک وصولی", true],
  ["pending_digital_verification", "Pending digital verification / زیرِ تصدیق ڈیجیٹل ادائیگیاں", true],
  ["pending_supplier_payment_amount", "Pending supplier payment verification / زیرِ تصدیق سپلائر ادائیگیاں", true],
];

const balanceCards = [
  ["cash_balance", "Recorded cash / درج نقد"],
  ["jazzcash_balance", "Recorded JazzCash / درج جاز کیش"],
  ["easypaisa_balance", "Recorded EasyPaisa / درج ایزی پیسہ"],
  ["bank_balance", "Recorded bank / درج بینک"],
  ["receivables", "Customer receivables / گاہکوں سے وصولی"],
  ["supplier_payables", "Supplier payables / سپلائر واجبات"],
  ["salary_liabilities", "Unpaid salaries / واجب الادا تنخواہیں"],
  ["customer_deposits", "Customer deposits / گاہکوں کی جمع رقم"],
  ["owner_contributions", "Owner contributions / مالک کی سرمایہ کاری"],
  ["owner_withdrawals", "Owner withdrawals / مالک کی نکاسی"],
  ["stock_in_transit", "Stock in transit / راستے میں مال"],
  ["funds_in_transit", "Funds in transit / راستے میں رقم"],
  ["due_from_branches", "Due from branches / دوسری شاخوں سے وصولی"],
  ["due_to_branches", "Due to branches / دوسری شاخوں کو واجب الادا"],
];

function groupedInteger(value) {
  return String(value).replace(/\B(?=(\d{3})+(?!\d))/g, ",");
}

function money(value) {
  if (value === null || value === undefined) return "Not reported";
  try {
    const paisa = BigInt(value);
    const negative = paisa < 0n;
    const absolute = negative ? -paisa : paisa;
    const rupees = absolute / 100n;
    const fractional = String(absolute % 100n).padStart(2, "0");
    return `${negative ? "−" : ""}PKR ${groupedInteger(rupees)}.${fractional}`;
  } catch {
    return "Not reported";
  }
}

function quantity(value) {
  if (value === null || value === undefined) return "Not reported";
  const scaled = BigInt(value);
  const whole = scaled / 1000n;
  const decimal = String(scaled % 1000n).padStart(3, "0").replace(/0+$/, "");
  return decimal ? `${groupedInteger(whole)}.${decimal}` : groupedInteger(whole);
}

function statusLabel(branch) {
  if (!branch.available) return "Unknown / نامعلوم";
  if (branch.connection === "online" && branch.freshness === "fresh" && branch.pending_events === 0
      && branch.failed_events === 0 && branch.unresolved_conflicts === 0) return "Online / آن لائن";
  if (branch.freshness === "stale" || branch.freshness === "delayed") return "Stale / پرانا ڈیٹا";
  if (branch.connection === "offline") return "Offline / آف لائن";
  if (branch.connection === "unknown") return "Unknown / نامعلوم";
  return "Incomplete / نامکمل";
}

function shortDate(value) {
  if (!value) return "Not reported";
  const date = new Date(value);
  return Number.isNaN(date.getTime()) ? value : date.toLocaleString("en-PK", {timeZone: "Asia/Karachi"});
}

function valueFor(value, isMoney) {
  if (value === null || value === undefined) return "Not reported";
  return isMoney ? money(value) : groupedInteger(value);
}

function Login({onLogin, busy, error, onRetry, training}) {
  const [username, setUsername] = useState("");
  const [password, setPassword] = useState("");
  return <main className="central-owner central-owner-login">
    <section className="central-owner-login-card">
      <LanguageSelect/>
      <p className="central-owner-kicker">{business.name} · <span lang="ur" dir="rtl">{business.nameUrdu}</span></p>
      {training && <TrainingIndicator />}
      <h1><T>{"Remote owner login "}</T><small lang="ur" dir="rtl">مالک کا محفوظ لاگ اِن</small></h1>
      <p><T>{"Sign in with your central owner account. Branch employee and synchronization credentials are not accepted here."}</T></p>
      {error && <p className="central-owner-error" role="alert"><T>{error}</T></p>}
      <form onSubmit={event => {
        event.preventDefault();
        onLogin(username.trim(), password);
      }}>
        <label><T>{"Username / صارف نام\r\n          "}</T><input autoComplete="username" value={username} onChange={event => setUsername(event.target.value)} required maxLength={48} />
        </label>
        <label><T>{"Password / پاس ورڈ\r\n          "}</T><input type="password" autoComplete="current-password" value={password}
            onChange={event => setPassword(event.target.value)} required maxLength={1024} />
        </label>
        <button className="central-owner-primary" disabled={busy}><T>{busy ? "Signing in…" : "Sign in / لاگ اِن"}</T></button>
      </form>
      {onRetry && <button className="central-owner-secondary" onClick={onRetry}><T>{"Retry connection"}</T></button>}
      <p className="central-owner-security-note"><T>{"Remote access requires an encrypted HTTPS connection."}</T></p>
    </section>
  </main>;
}

function MetricGrid({metrics, cards}) {
  return <div className="central-owner-metric-grid">
    {cards.map(([key, label, isMoney = true]) => <article className="central-owner-metric" key={key}>
      <h3><T>{label}</T></h3>
      <strong>{valueFor(metrics?.[key], isMoney)}</strong>
    </article>)}
  </div>;
}

function PeriodComparison({current, previous, period}) {
  if (period.comparable === false) return <p className="central-owner-warning" role="status"><T>{"\r\n    Previous period comparison unavailable. Both periods need complete coverage for the same branches.\r\n    "}</T>{" "}<span lang="ur" dir="rtl">نامکمل معلومات کی وجہ سے موازنہ دستیاب نہیں۔</span>
  </p>;
  const difference = key => {
    if (current?.[key] === null || current?.[key] === undefined
        || previous?.[key] === null || previous?.[key] === undefined) return null;
    try {
      return (BigInt(current[key]) - BigInt(previous[key])).toString();
    } catch {
      return null;
    }
  };
  return <div className="central-owner-comparison">
    <h3><T>{"Previous equivalent period / گزشتہ مماثل مدت"}</T></h3>
    <p>{period.start}<T>{" through "}</T>{period.end}<T>{" · differences are current period minus prior period."}</T></p>
    <div className="central-owner-comparison-grid">
      {[
        ["total_sales", "Total sales difference / فروخت کا فرق"],
        ["net_profit", "Net profit difference / خالص منافع کا فرق"],
      ].map(([key, label]) => <article key={key}>
        <span><T>{label}</T></span><strong>{money(difference(key))}</strong>
      </article>)}
    </div>
  </div>;
}

function BranchStatus({branches}) {
  return <div className="central-owner-branch-grid">
    {branches.map(branch => <article className="central-owner-branch-card" key={branch.id}>
      <header>
        <div><h3>{branch.name}</h3><span>{branch.id}</span></div>
        <span className={`central-owner-state central-owner-state--${branch.freshness}`}>{statusLabel(branch)}</span>
      </header>
      <dl>
        <div><dt><T>{"Connection"}</T></dt><dd>{branch.connection}</dd></div>
        <div><dt><T>{"Last successful sync"}</T></dt><dd>{shortDate(branch.last_successful_sync)}</dd></div>
        <div><dt><T>{"Last data coverage"}</T></dt><dd>{branch.last_data_coverage || "Unknown"}</dd></div>
        <div><dt><T>{"Last report received"}</T></dt><dd>{shortDate(branch.telemetry_received_at)}</dd></div>
        <div><dt><T>{"Pending events"}</T></dt><dd>{branch.pending_events ?? "Unknown"}</dd></div>
        <div><dt><T>{"Failed events"}</T></dt><dd>{branch.failed_events ?? "Unknown"}</dd></div>
        <div><dt><T>{"Unresolved conflicts"}</T></dt><dd>{branch.unresolved_conflicts ?? "Unknown"}</dd></div>
        <div><dt><T>{"Daily closing"}</T></dt><dd>{branch.last_daily_closing?.day || "Not reported"} · {branch.last_daily_closing?.state || "Unknown"}</dd></div>
        <div><dt><T>{"Last successful backup"}</T></dt><dd><T>{branch.backup_health?.status_available
          ? shortDate(branch.backup_health.last_successful_at) : "Unknown"}</T></dd></div>
        <div><dt><T>{"Backup status"}</T></dt><dd><T>{branch.freshness === "fresh" && branch.backup_health?.status_available
          ? branch.backup_health.no_successful_backup ? "No successful backup"
            : branch.backup_health.overdue ? "Overdue" : "Current"
          : "Unknown"}</T></dd></div>
      </dl>
      {branch.reconciliation && <p className={branch.reconciliation.matches ? "central-owner-good" : "central-owner-error"}><T>{"\r\n        Inventory / ledger controls: "}</T><T>{branch.reconciliation.matches ? "Reconciled" : "Mismatch"}</T> · {shortDate(branch.reconciliation.recorded_at)}
      </p>}
      {branch.warnings?.map(warning => <p className="central-owner-warning" key={warning}>{warning}</p>)}
    </article>)}
  </div>;
}

function InventoryTable({branches}) {
  const rows = branches.flatMap(branch => (branch.inventory?.items || []).map(item => ({...item, branch: branch.id})));
  if (!rows.length) return <p className="central-owner-muted"><T>{"Inventory data is unavailable for the selected branches."}</T></p>;
  return <div className="central-owner-table-wrap"><table>
    <caption><T>{"Inventory quantities and current carrying values"}</T></caption>
    <thead><tr><th><T>{"Branch"}</T></th><th><T>{"Product / مصنوعات"}</T></th><th><T>{"Category"}</T></th><th><T>{"Quantity"}</T></th><th><T>{"Low-stock level"}</T></th><th><T>{"Carrying value"}</T></th></tr></thead>
    <tbody>{rows.map(item => <tr key={`${item.branch}-${item.product_id}`}>
      <td>{item.branch}</td><td>{item.name}</td><td>{item.category}</td>
      <td>{quantity(item.quantity_micro)} {item.unit}</td><td>{quantity(item.minimum_micro)} {item.unit}</td>
      <td>{money(item.carrying_paisa)}</td>
    </tr>)}</tbody>
  </table></div>;
}

function CentralOwnerDashboard({user, onLogout, logoutError, training}) {
  const [today] = useState(()=>new Intl.DateTimeFormat("en-CA", {timeZone: "Asia/Karachi"}).format(new Date()));
  const [filters, setFilters] = useState({branch: "all", period: "today", start: today, end: today});
  const [applied, setApplied] = useState({branch: "all", period: "today"});
  const [data, setData] = useState(null);
  const [error, setError] = useState("");
  const [loading, setLoading] = useState(false);
  const [exporting, setExporting] = useState(false);

  const load = useCallback(async (selected = applied) => {
    setLoading(true);
    setError("");
    try {
      const params = {branch: selected.branch, period: selected.period};
      if (selected.period === "custom") {
        params.start = selected.start;
        params.end = selected.end;
      }
      const response = await centralOwnerApi.get("/owner/dashboard", {params});
      setData(response.data);
    } catch (failure) {
      setData(null);
      if (failure.response?.status === 401) {
        window.dispatchEvent(new Event("central-owner-session-ended"));
        return;
      }
      setError(failure.response?.status === 422
        ? "Choose a valid Pakistan business-date range."
        : "The central dashboard could not load. Check the secure connection and try again.");
    } finally {
      setLoading(false);
    }
  }, [applied]);

  useEffect(() => { load(applied); }, [load, applied]);

  const branches = useMemo(()=>data?.branches || [],[data]);
  const barData = useMemo(() => {
    const values = branches.filter(item => item.financial).map(item => Number(item.financial.total_sales || 0));
    const maximum = Math.max(1, ...values);
    return branches.map(item => ({
      ...item, width: item.financial ? Math.max(2, Number(item.financial.total_sales || 0) * 100 / maximum) : 0,
    }));
  }, [branches]);

  async function apply(event) {
    event.preventDefault();
    const next = {...filters};
    setApplied(next);
    setData(null);
  }

  async function download() {
    setExporting(true);
    setError("");
    try {
      const params = {branch: applied.branch, period: applied.period};
      if (applied.period === "custom") {
        params.start = applied.start;
        params.end = applied.end;
      }
      const response = await centralOwnerApi.get("/owner/dashboard.csv", {params, responseType: "blob"});
      const url = URL.createObjectURL(response.data);
      const link = document.createElement("a");
      link.href = url;
      link.download = `central-owner-${applied.branch}-${data?.end || today}.csv`;
      link.click();
      setTimeout(() => URL.revokeObjectURL(url), 1000);
    } catch {
      setError("The report could not be exported. Please retry.");
    } finally {
      setExporting(false);
    }
  }

  const change = event => setFilters(current => ({...current, [event.target.name]: event.target.value}));
  const anchors = {
    "Low stock": "#central-inventory", "Out of stock": "#central-inventory",
    "Digital customer payments to review": "#central-financial",
    "Unclosed business-day registers": "#central-sync",
    "Unresolved transfer discrepancies": "#central-transfers",
    "Transfers awaiting receipt": "#central-transfers",
    "Transfers awaiting approval": "#central-transfers",
    "Unresolved synchronization conflicts": "#central-sync",
    "Synchronization failures": "#central-sync", "Stale branch data": "#central-sync",
    "Overdue customer balance": "#central-financial",
    "Supplier payments awaiting verification": "#central-financial",
    "Recorded supplier payables": "#central-financial",
    "Unpaid employee salaries": "#central-financial",
    "Expenses awaiting approval": "#central-sync",
    "Payroll runs awaiting approval": "#central-financial",
    "Customer grinding orders collected": "#central-inventory",
    "No successful central backup": "#central-backups", "Central backup overdue": "#central-backups",
    "Central backup failed": "#central-backups", "Central secondary backup unavailable": "#central-backups",
    "Insufficient central backup storage": "#central-backups",
    "Central recovery rehearsal failed": "#central-backups",
    "Branch backup health unavailable": "#central-sync", "No successful database backup": "#central-sync",
    "Branch database backup overdue": "#central-sync", "Branch database backup failed": "#central-sync",
    "Secondary backup destination unavailable": "#central-sync", "Corrupted database backup": "#central-sync",
    "Insufficient branch backup storage": "#central-sync",
    "Corrupted central backup": "#central-backups",
    "Backup recovery rehearsal failed": "#central-sync",
  };

  return <main className="central-owner">
    {training && <TrainingIndicator />}
    <header className="central-owner-header">
      <div>
        <p className="central-owner-kicker">{business.name} · <span lang="ur" dir="rtl">{business.nameUrdu}</span></p>
        <h1><T>{"Remote owner dashboard "}</T><small lang="ur" dir="rtl">مرکزی مالک ڈیش بورڈ</small></h1>
        <p><T>{training ? "Owner account" : `Signed in as ${user.username}`}</T><T>{" · Pakistan business dates"}</T></p>
        {logoutError && <p className="central-owner-error" role="alert">{logoutError}</p>}
      </div>
      <div className="central-owner-header-actions">
        <LanguageSelect/>
        <button className="central-owner-secondary" onClick={() => window.print()}><T>{"Print / پرنٹ"}</T></button>
        <button className="central-owner-secondary" onClick={onLogout}><T>{"Sign out / لاگ آؤٹ"}</T></button>
      </div>
    </header>

    <section className="central-owner-panel central-owner-filters" aria-label="Report filters">
      <form onSubmit={apply}>
        <label><T>{"Branch / شاخ\r\n          "}</T><select name="branch" value={filters.branch} onChange={change}>
            <option value="all"><T>{"All branches / تمام شاخیں"}</T></option>
            <option value="PF"><T>{"Police Foundation (PF)"}</T></option>
            <option value="PWD"><T>{"PWD"}</T></option>
            <option value="GT"><T>{"Ghori Town (GT)"}</T></option>
          </select>
        </label>
        <label><T>{"Reporting period / مدت\r\n          "}</T><select name="period" value={filters.period} onChange={change}>
            {Object.entries(periods).map(([key, label]) => <option key={key} value={key}><T>{label}</T></option>)}
          </select>
        </label>
        {filters.period === "custom" && <>
          <label><T>{"From / آغاز"}</T><input type="date" name="start" value={filters.start} max={filters.end || today} onChange={change} required /></label>
          <label><T>{"Through / اختتام"}</T><input type="date" name="end" value={filters.end} min={filters.start || undefined} max={today} onChange={change} required /></label>
        </>}
        <button className="central-owner-primary" disabled={loading || exporting}><T>{"Apply / لاگو کریں"}</T></button>
      </form>
    </section>

    <CentralBackupPanel />

    {error && <p className="central-owner-error" role="alert"><T>{error}</T></p>}
    {loading && <p className="central-owner-loading" role="status"><T>{"Loading synchronized report…"}</T></p>}
    {data && <>
      <section className={`central-owner-coverage ${data.coverage.complete ? "central-owner-coverage--complete" : "central-owner-coverage--partial"}`}>
        <div>
          <strong><T>{data.coverage.complete ? "All selected branches were current at report time" : "Incomplete synchronized coverage"}</T></strong>
          <p>{data.start}<T>{" through "}</T>{data.end}<T>{" · Included: "}</T>{data.coverage.included_branches.join(", ") || "none"}
            <T>{data.coverage.excluded_branches.length ? ` · Excluded: ${data.coverage.excluded_branches.join(", ")}` : ""}</T></p>
          <p><T>{"Snapshot from "}</T>{shortDate(data.generated_at)}<T>{". Apply filters again to refresh."}</T></p>
          {!data.coverage.complete && <p><T>{"Figures include only reported data and may be out of date. Missing branches are excluded."}</T></p>}
        </div>
        <button className="central-owner-secondary" onClick={download} disabled={exporting || loading}>
          <T>{exporting ? "Exporting…" : "Export CSV / CSV"}</T>
        </button>
        {data.coverage.warnings.length > 0 && <ul>{data.coverage.warnings.map(warning => <li key={warning}>{warning}</li>)}</ul>}
      </section>

      <section className="central-owner-panel" id="central-financial">
        <SectionHeading title="Financial overview" urdu="مالی خلاصہ" subtitle="Revenue, profit, receipts, and recorded balances are shown separately." />
        <MetricGrid metrics={data.summary} cards={financialCards} />
        <h3><T>{"Recorded balances & obligations / درج شدہ بیلنس اور واجبات"}</T></h3>
        <MetricGrid metrics={data.summary} cards={balanceCards.map(([key, label]) => [key, label, true])} />
        <PeriodComparison current={data.summary} previous={data.previous.summary} period={data.previous} />
        <p className="central-owner-muted"><T>{"Cash, bank and wallet balances come from the ledger. Verify physical cash by counting it and compare digital balances with independent statements. Salary expense is included in operating expenses. Internal branch transfers are excluded from sales and profit."}</T></p>
        <h3><T>{"Recorded ledger account balances / درج شدہ کھاتے"}</T></h3>
        {branches.some(branch => branch.financial?.recorded_account_balances) ? <div className="central-owner-table-wrap">
          <table><thead><tr><th><T>{"Branch"}</T></th><th><T>{"Account"}</T></th><th><T>{"Category"}</T></th><th><T>{"Recorded balance"}</T></th></tr></thead>
            <tbody>{branches.flatMap(branch => (branch.financial?.recorded_account_balances || []).map((account, index) =>
              <tr key={`${branch.id}-${account.account}-${index}`}><td>{branch.id}</td><td>{account.account}</td>
                <td>{account.category}</td><td>{money(account.balance_paisa)}</td></tr>))}</tbody>
          </table>
        </div> : <p className="central-owner-muted"><T>{"Account descriptors are not available for the selected branch data."}</T></p>}
        <div className="central-owner-chart" aria-label="Branch sales comparison">
          {barData.map(item => <div className="central-owner-chart-row" key={item.id}>
            <span>{item.name}</span><div><i style={{width: `${item.width}%`}} /></div>
            <strong><T>{item.financial ? money(item.financial.total_sales) : "Not reported"}</T></strong>
          </div>)}
        </div>
      </section>

      <section className="central-owner-panel" id="central-attention">
        <SectionHeading title="Owner Attention Center" urdu="مالک کی توجہ کے امور" subtitle="Current branch-reported actions and central synchronization warnings." />
        {data.attention.length ? <div className="central-owner-table-wrap"><table>
          <thead><tr><th><T>{"Branch"}</T></th><th><T>{"Attention item"}</T></th><th><T>{"Value"}</T></th><th><T>{"Details"}</T></th></tr></thead>
          <tbody>{data.attention.map((item, index) => <tr key={`${item.branch}-${item.metric}-${index}`}>
            <td>{item.branch}</td><td>{item.metric}</td>
            <td>{item.unit === "paisa" ? money(item.value) : `${item.value ?? "Not reported"}${item.unit === "grams" ? " g" : ""}`}</td>
            <td><a href={anchors[item.metric] || "#central-sync"}><T>{"View details"}</T></a></td>
          </tr>)}</tbody>
        </table></div> : <p className="central-owner-good"><T>{"No reported owner-attention items."}</T></p>}
      </section>

      <section className="central-owner-panel" id="central-sync">
        <SectionHeading title="Branch synchronization status" urdu="شاخوں کی ہم آہنگی" subtitle="Historical data alone does not mean a branch is online." />
        <BranchStatus branches={branches} />
      </section>

      <section className="central-owner-panel" id="central-inventory">
        <SectionHeading title="Inventory monitoring" urdu="ذخیرے کی نگرانی" subtitle="Inventory and carrying values reflect each branch’s latest synchronized snapshot." />
        <div className="central-owner-branch-grid">
          {branches.filter(item => item.available).map(branch => <article className="central-owner-branch-card" key={`${branch.id}-inventory`}>
            <h3>{branch.name}</h3>
            <p><T>{branch.inventory ? `${branch.inventory.item_count} tracked products · ${money(branch.inventory.carrying_paisa)}` : "Inventory unavailable"}</T>
              <T>{branch.inventory ? ` · reconciliation ${branch.inventory.reconciliation}` : ""}</T></p>
            {branch.inventory && <p><T>{"Low stock: "}</T>{branch.inventory.low_stock.length}<T>{" · Out of stock: "}</T>{branch.inventory.out_of_stock.length}</p>}
            <h4><T>{"Best-selling items (selected period)"}</T></h4>
            {branch.best_selling?.length ? <ul>{branch.best_selling.map(item => <li key={item.product_id}>
              {item.name} · {quantity(item.quantity_micro)} {item.unit} · {money(item.revenue_paisa)}<T>{" sales\r\n            "}</T></li>)}</ul> : <p className="central-owner-muted"><T>{"No synchronized product-sales detail for this period."}</T></p>}
            <h4><T>{"Slow-moving products (30-day lookback)"}</T></h4>
            {branch.slow_moving === null ? <p className="central-owner-muted"><T>{"Not enough synchronized history."}</T></p>
              : <p><T>{branch.slow_moving.length ? branch.slow_moving.map(item => item.name).join(", ") : "No stock items met this condition."}</T></p>}
            <h4><T>{"Recent purchases"}</T></h4>
            {branch.recent_purchases?.length ? <ul>{branch.recent_purchases.map((purchase, index) =>
              <li key={`${purchase.date}-${index}`}>{purchase.date} · {money(purchase.total_paisa)} · {purchase.lines.length}<T>{" lines"}</T></li>)}</ul>
              : <p className="central-owner-muted"><T>{"No purchases reported in this period."}</T></p>}
          </article>)}
        </div>
        <InventoryTable branches={branches} />
        <div className="central-owner-branch-grid">
          {branches.filter(item => item.available).map(branch => <article className="central-owner-branch-card" key={`${branch.id}-operations`}>
            <h3>{branch.name}<T>{" · Stock and production"}</T></h3>
            {branch.recent_stock_activity?.length ? <ul>{branch.recent_stock_activity.map((activity, index) =>
              <li key={`${activity.product_id}-${activity.date}-${index}`}>{activity.date} · {activity.movement_type} · {quantity(Math.abs(activity.quantity_change))} {activity.unit}</li>)}</ul>
              : <p className="central-owner-muted"><T>{"No recent stock movements reported."}</T></p>}
            {branch.production?.map(item => <p key={item.metric}>{item.metric}: {item.unit === "paisa" ? money(item.value) : `${item.value ?? "Not reported"}${item.unit === "grams" ? " g" : ""}`}</p>)}
          </article>)}
        </div>
      </section>

      <section className="central-owner-panel" id="central-transfers">
        <SectionHeading title="Inter-branch transfers" urdu="شاخوں کے درمیان منتقلی" subtitle="Internal stock and funds movement is not treated as sales revenue or profit." />
        {data.transfers.length ? <div className="central-owner-table-wrap"><table>
          <thead><tr><th><T>{"Type"}</T></th><th><T>{"From"}</T></th><th><T>{"To"}</T></th><th><T>{"Status"}</T></th><th><T>{"Remaining quantity lines"}</T></th><th><T>{"Funds remaining"}</T></th><th><T>{"Last updated"}</T></th></tr></thead>
          <tbody>{data.transfers.map(item => <tr key={item.transfer_id}>
            <td>{item.kind}</td><td>{item.source}</td><td>{item.destination}</td><td><T>{item.status}</T></td>
            <td>{item.remaining_quantity_lines}</td><td>{money(item.funds_remaining_paisa)}</td><td>{shortDate(item.last_updated)}</td>
          </tr>)}</tbody>
        </table></div> : <p className="central-owner-muted"><T>{"No synchronized transfers are available for the selected branches."}</T></p>}
      </section>

      <footer className="central-owner-footer">
        <p>{data.financial_notes.join(" ")}</p>
        <p><T>{"Central service is read-only for business records. Local branch operation remains available when internet service is interrupted."}</T></p>
      </footer>
    </>}
  </main>;
}

function SectionHeading({title, urdu, subtitle}) {
  return <header className="central-owner-section-heading">
    <div><h2><T>{title}</T> <small lang="ur" dir="rtl">{urdu}</small></h2><p>{subtitle}</p></div>
  </header>;
}

export default function CentralOwnerPortal() {
  const [training, setTraining] = useState(false);
  useEffect(() => {
    const controller = new AbortController();
    centralOwnerApi.get("/owner/system/mode", {signal:controller.signal})
      .then(({data}) => { if (!controller.signal.aborted) setTraining(data.training_environment === true); }).catch(() => {});
    return () => controller.abort();
  }, []);
  const [auth, setAuth] = useState("checking");
  const [user, setUser] = useState(null);
  const [authError, setAuthError] = useState("");
  const [busy, setBusy] = useState(false);
  const [logoutError, setLogoutError] = useState("");

  const checkSession = useCallback(async () => {
    setAuth("checking");
    setAuthError("");
    try {
      const response = await centralOwnerApi.get("/owner/auth/me");
      setUser(response.data);
      setAuth("authenticated");
    } catch (failure) {
      setUser(null);
      if (failure.response?.status === 401) setAuth("login");
      else {
        setAuth("login");
        setAuthError("The central service is unavailable. Verify its address and secure connection.");
      }
    }
  }, []);

  useEffect(() => { checkSession(); }, [checkSession]);
  useEffect(() => {
    const expired = () => {
      setUser(null);
      setAuth("login");
      setAuthError("Your owner session expired. Please sign in again.");
    };
    window.addEventListener("central-owner-session-ended", expired);
    return () => window.removeEventListener("central-owner-session-ended", expired);
  }, []);

  async function login(username, password) {
    setBusy(true);
    setAuthError("");
    try {
      const response = await centralOwnerApi.post("/owner/auth/login", {username, password});
      setUser(response.data);
      setAuth("authenticated");
    } catch (failure) {
      if (failure.response?.status === 429) setAuthError("Too many sign-in attempts. Wait 15 minutes before trying again.");
      else if (failure.response?.status === 401) setAuthError("The username or password was not accepted.");
      else if (failure.response?.status === 403) setAuthError("Owner login is not allowed from this web origin.");
      else setAuthError("Unable to sign in to the central service. Check the secure connection.");
    } finally {
      setBusy(false);
    }
  }

  async function logout() {
    try {
      await centralOwnerApi.post("/owner/auth/logout");
      setLogoutError("");
      setUser(null);
      setAuth("login");
    } catch {
      setLogoutError("Unable to revoke this owner session. Retry sign out while connected.");
    }
  }

  if (auth === "checking") return <main className="central-owner"><p role="status"><T>{"Checking central owner session…"}</T></p></main>;
  if (auth !== "authenticated" || !user) return <Login onLogin={login} busy={busy} error={authError} onRetry={checkSession} training={training} />;
  return <CentralOwnerDashboard user={user} onLogout={logout} logoutError={logoutError} training={training} />;
}
