// text-localized
import {T} from "../ui/Language";
import { useEffect, useState } from "react";
import { useLocation, useOutletContext } from "react-router-dom";
import api from "../services/api";
import { displayLabel, presentationData } from "../business";

const roles = ["CASHIER", "CHAKKI_WORKER", "BRANCH_MANAGER", "OWNER"];
const roleNames = {CASHIER:"Cashier (makes sales)", CHAKKI_WORKER:"Chakki worker (grinding)", BRANCH_MANAGER:"Manager", OWNER:"Owner (sees everything)"};
// Cost prices, profit, account balances and payroll are owner-only on the server, so they are not offered here.
const grants = ["inventory", "stock", "archive", "pos", "verify_payments", "purchase_entry", "goods_receipt", "supplier_payments", "purchase_returns", "expense_entry", "expense_review", "attendance", "own_payslips", "closing_submit", "closing_review", "chakki_entry", "chakki_review", "credit_manage"];
grants.push("transfer_dispatch", "transfer_receive");
const actionLabels={pos:'Make sales / فروخت کریں',inventory:'Manage inventory / سامان کا انتظام',stock:'Adjust stock / اسٹاک درست کریں',goods_receipt:'Receive stock / سامان وصول کریں',credit_manage:'Receive customer payments and manage Udhaar / ادھار اور وصولیاں',expense_entry:'Record expenses / خرچ درج کریں',closing_submit:'Close daily cash / روزانہ کیش بند کریں',chakki_entry:'Manage grinding orders / پسائی کے آرڈر',own_payslips:'View own payslips / اپنی تنخواہ کی پرچی'};
const confidential=new Set(['expense_review','closing_review','verify_payments','supplier_payments','chakki_review']);
const empty = { full_name: "", username: "", phone: "", role: "CASHIER", active: true, branch_ids: [], grants: [], password: "" };
const pkt = new Intl.DateTimeFormat("en-PK", { timeZone: "Asia/Karachi", dateStyle: "medium", timeStyle: "short" });
const timestamp = value => value ? pkt.format(new Date(value.replace(" ", "T") + "Z")) : "—";

export default function Employees() {
  const session = useOutletContext();
  const [employees, setEmployees] = useState([]);
  const [activity, setActivity] = useState(null);
  const [revision, setRevision] = useState(0);
  const adding = useLocation().state?.add === true;
  const [editor, setEditor] = useState(() => adding ? { mode: "add" } : null);
  const [values, setValues] = useState(() => ({ ...empty, branch_ids: session.branches.slice(0, 1).map(branch => branch.id) }));
  const [showOff, setShowOff] = useState(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [notice, setNotice] = useState("");
  const authorized = session.permissions.includes("employees");

  useEffect(() => {
    if (!authorized) return;
    const controller = new AbortController();
    api.get("/employees", { signal: controller.signal, timeout: 10000 })
      .then(({ data }) => setEmployees(data))
      .catch(failure => { if (!controller.signal.aborted) setError(failure.response?.data?.error?.message || "Could not load employees."); });
    return () => controller.abort();
  }, [authorized, revision]);

  function open(mode, employee) {
    setError("");
    setNotice("");
    setEditor({ mode, employee });
    setValues(employee ? {
      full_name: employee.full_name, username: employee.username, phone: employee.phone || "", role: employee.role,
      active: Boolean(employee.active), branch_ids: employee.branches.map(branch => branch.id), grants: employee.grants.filter(grant => grants.includes(grant)), password: ""
    } : { ...empty, branch_ids: session.branches.slice(0, 1).map(branch => branch.id) });
  }

  function select(key, value) {
    setValues(previous => ({ ...previous, [key]: previous[key].includes(value)
      ? previous[key].filter(item => item !== value) : [...previous[key], value] }));
  }

  async function save(event) {
    event.preventDefault();
    if (busy) return;
    const { employee, mode } = editor;
    const { password, ...profile } = values;
    setBusy(true);
    setError("");
    try {
      if (mode === "reset") await api.post(`/employees/${employee.id}/reset-password`, { password });
      else if (mode === "edit") await api.put(`/employees/${employee.id}`, profile);
      else await api.post("/employees", { ...profile, password });
      setValues(empty);
      setEditor(null);
      setNotice("Account settings saved.");
      setRevision(value => value + 1);
    } catch (failure) {
      setError(failure.response?.data?.error?.fields?.[0]?.message || failure.response?.data?.error?.message || "Could not save the account.");
    } finally { setBusy(false); }
  }

  async function loadActivity(before) {
    setError("");
    try {
      const { data } = await api.get("/employees/activity", { params: { before_id: before } });
      setActivity(current => ({ ...data, records: before ? [...current.records, ...data.records] : data.records }));
    } catch (failure) {
      setError(failure.response?.data?.error?.message || "Could not load activity.");
    }
  }

  if (!authorized) return <p className="error"><T>{"Employee Management is available to owners."}</T></p>;

  return <section className="employee-management simple-page">
    <div className="page-heading"><h1><T>Staff</T></h1>
      <button className="primary-btn" type="button" onClick={() => open("add")}><T>{"Add person"}</T></button>
    </div>
    {error && <p className="error" role="alert"><T>{error}</T></p>}
    {notice && <p role="status"><T>{notice}</T></p>}
    {editor && <form className="panel employee-form" onSubmit={save}>
      <h2><T>{editor.mode === "reset" ? "Reset password" : editor.mode === "add" ? "Add person" : "Edit person"}</T></h2>
      <fieldset className="inv-form-grid" disabled={busy}>
        {editor.mode !== "reset" && <>
          {[["full_name", "Full name"], ["username", "Username"], ["phone", "Phone (optional)"]].map(([key, label]) =>
              <label key={key}><T>{label}</T><input name={key} required={key !== "phone"} value={values[key]}
              onChange={event => setValues({ ...values, [key]: event.target.value })} /></label>
          )}
          <label><T>{"Role "}</T><select value={values.role} onChange={event => setValues({ ...values, role: event.target.value, grants: [] })}>
            {roles.map(role => <option key={role} value={role}><T>{roleNames[role]}</T></option>)}
          </select></label>
          {values.role !== "OWNER" && <p className="simple-hint"><T>Staff cannot see cost prices, profit, reports, bank balances or salaries.</T></p>}
          <div className="employee-toggles"><strong><T>{"Works at"}</T></strong>
            {session.branches.map(branch => <label key={branch.id}><input type="checkbox" checked={values.branch_ids.includes(branch.id)}
              onChange={() => select("branch_ids", branch.id)} /> {branch.name}</label>)}
          </div>
          {values.role !== "OWNER" && <details className="form-advanced"><summary><T>{"Allow more work (optional)"}</T></summary><div className="employee-toggles"><strong>Allowed actions / مجاز کام</strong><p>Role selection uses existing permissions. Changes apply only when saved.</p>
            <p>Check prices is included for all roles. Cashiers include sales and customer payments; workers include grinding orders. <span lang="ur" dir="rtl">تمام کردار قیمتیں دیکھ سکتے ہیں۔ کیشیئر فروخت اور وصولیاں، اور چکی کارکن پسائی کے آرڈر سنبھال سکتا ہے۔</span></p>
            <button type="button" className="secondary-btn" onClick={()=>setValues({...values,grants:values.role==='BRANCH_MANAGER'?['inventory','stock']:[]})}>Use basic role preset / بنیادی اجازتیں منتخب کریں</button>
            <label><input type="checkbox" checked disabled/>Check prices / قیمتیں دیکھیں</label>
            {values.role==='CASHIER'&&<><label><input type="checkbox" checked disabled/>{actionLabels.pos}</label><label><input type="checkbox" checked disabled/>Receive customer payments / گاہک سے ادائیگی وصول کریں</label></>}
            {values.role==='CHAKKI_WORKER'&&<label><input type="checkbox" checked disabled/>{actionLabels.chakki_entry}</label>}
            {grants.filter(grant => !confidential.has(grant)).filter(grant => values.role === "BRANCH_MANAGER" || grant === "own_payslips" || (values.role === "CASHIER" && ["expense_entry","closing_submit"].includes(grant))).map(grant => <label key={grant}><input type="checkbox" checked={values.grants.includes(grant)} onChange={() => select("grants", grant)} /> {actionLabels[grant] || <T>{grant}</T>}</label>)}
          </div>{values.role==='BRANCH_MANAGER'&&<details><summary>Money approvals / رقم کی منظوری</summary>{grants.filter(g=>confidential.has(g)).map(grant=><label key={grant}><input type="checkbox" checked={values.grants.includes(grant)} onChange={()=>select('grants',grant)}/><T>{grant}</T></label>)}</details>}</details>}
          <label className="employee-active"><input type="checkbox" checked={values.active} onChange={event => setValues({ ...values, active: event.target.checked })} /><T>{" Active account"}</T></label>
        </>}
        {editor.mode !== "edit" && <label><T>{"Temporary password (5 or more digits)\r\n          "}</T><input type="password" autoComplete="new-password" minLength={5} maxLength={128} value={values.password}
            onChange={event => setValues({ ...values, password: event.target.value })} required />
        </label>}
      </fieldset>
      <div className="employee-actions">
        <button className="primary-btn" disabled={busy}><T>{busy ? "Saving…" : "Save"}</T></button>
        <button type="button" className="secondary-btn" disabled={busy} onClick={() => { setEditor(null); setValues(empty); }}><T>{"Cancel"}</T></button>
      </div>
    </form>}
    <ul className="simple-list staff-list">{employees.filter(employee => employee.active || showOff).map(employee => <li key={employee.id}><div>
      <span className="staff-letter" aria-hidden="true">{employee.full_name.slice(0, 1).toUpperCase()}</span>
      <span><b>{employee.full_name}</b><small>{employee.username} · <T>{employee.role === "OWNER" ? "Owner" : roleNames[employee.role]}</T></small>
        <small>{employee.branches.map(branch => branch.name).join(", ")} · <T>{"Last sign in"}</T> {timestamp(employee.last_login)}</small>
        {!employee.active && <mark><T>{"Inactive"}</T></mark>}</span>
      <div className="employee-actions"><button className="secondary-btn" onClick={() => open("edit", employee)}><T>{"Edit"}</T></button>
        <button className="secondary-btn" onClick={() => open("reset", employee)}><T>{"Reset password"}</T></button></div>
    </div></li>)}</ul>
    {!showOff && employees.some(employee => !employee.active) && <button type="button" className="simple-more" onClick={() => setShowOff(true)}><T>Show switched-off people</T></button>}
    <div className="panel employee-form">
      <button className="secondary-btn" onClick={() => loadActivity(null)}><T>{"Activity History "}</T><span lang="ur" dir="rtl">سرگرمی کی تاریخ</span></button>
      {activity && <ol className="inv-movement-list">{activity.records.map(record => <li key={record.id}>
        <strong>{displayLabel(record.action).replaceAll("_", " ")}</strong><span>{record.full_name || "Unknown employee"} · {timestamp(record.created_at)}<T>{" PKT"}</T></span>
        <span>{record.record && `Record ${record.record}`} {record.branch_id && `· Branch ${record.branch_id}`}</span>
        {(record.before_values || record.after_values) && <details><summary><T>{"Recorded changes"}</T></summary>
          {record.before_values && <pre>{JSON.stringify(presentationData(JSON.parse(record.before_values)), null, 2)}</pre>}
          {record.after_values && <pre>{JSON.stringify(presentationData(JSON.parse(record.after_values)), null, 2)}</pre>}
        </details>}
      </li>)}</ol>}
      {activity?.next_before_id && <button className="secondary-btn" onClick={() => loadActivity(activity.next_before_id)}><T>{"Load older activity"}</T></button>}
    </div>
  </section>;
}
