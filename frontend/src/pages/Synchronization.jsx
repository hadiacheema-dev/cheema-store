// text-localized
import {T} from "../ui/Language";
import { useEffect, useState } from "react";
import { useOutletContext } from "react-router-dom";
import api from "../services/api";
import "./Purchases.css";

const transportLabels = {ONLINE:"Online", OFFLINE:"Offline", NOT_CONFIGURED:"Central transport not configured"};
const localDate = new Intl.DateTimeFormat("en-PK", {dateStyle:"medium",timeStyle:"short",timeZone:"Asia/Karachi"});
function timestamp(value, empty = "—") {
  return value ? localDate.format(new Date(value.includes("T") ? value : `${value.replace(" ","T")}Z`)) : empty;
}

export default function Synchronization() {
  const employee = useOutletContext();
  const [result, setResult] = useState(null);
  const [error, setError] = useState("");
  const [notice, setNotice] = useState("");
  const [busy, setBusy] = useState(false);
  const [refresh, setRefresh] = useState(0);
  const owner = employee.role === "OWNER";

  useEffect(() => {
    if (!owner) return;
    const controller = new AbortController();
    let loading = false;
    async function load() {
      if (loading) return;
      loading = true;
      try {
        const response = await api.get("/synchronization/status", {signal:controller.signal, timeout:10000});
        if (!controller.signal.aborted) setResult(response.data);
      } catch (failure) {
        if (!controller.signal.aborted) setError(failure.response?.data?.error?.message || "Local database status is unavailable.");
      } finally {
        loading = false;
      }
    }
    load();
    const timer = setInterval(load, 10000);
    return () => { controller.abort(); clearInterval(timer); };
  }, [owner, refresh]);

  async function run(action) {
    setBusy(true);
    setError("");
    setNotice("");
    try {
      await api.post(`/synchronization/${action}`, null, {timeout:10000});
      setNotice("Synchronization scheduled. Local work can continue.");
      setRefresh(value => value + 1);
    } catch (failure) {
      setError(failure.response?.data?.error?.message || "Unable to schedule synchronization.");
    } finally {
      setBusy(false);
    }
  }

  return <div className="purchase-page">
    <section className="panel">
      <h1><T>{"Synchronization status "}</T><small lang="ur" dir="rtl">ہم آہنگی کی صورتحال</small></h1>
      {!owner && <p><T>{"Synchronization status requires an owner account."}</T></p>}
      {owner && <div className="financial-buttons">
        <button className="secondary-btn" onClick={() => {setError(""); setRefresh(value => value + 1);}}><T>{"Refresh status"}</T></button>
        {result && result.transport !== "NOT_CONFIGURED" && <>
          <button className="primary-btn" disabled={busy} onClick={() => run("run")}><T>{"Sync Now"}</T></button>
          <button className="secondary-btn" disabled={busy} onClick={() => run("retry")}><T>{"Retry Failed Events"}</T></button>
        </>}
      </div>}
      {notice && <p role="status"><T>{notice}</T></p>}
      {error && <p role="alert" className="error"><T>{error}</T></p>}
      {owner && !result && !error && <p role="status"><T>{"Checking the local database…"}</T></p>}
      {result && <>
        <p><T>{"Local SQLite available · Schema "}</T>{result.schema_version}</p>
        <p><T>{result.branch_bound ? "Branch-bound installation" : "Shared installation"}</T> · {transportLabels[result.transport]}</p>
        <details><summary><T>Connection details</T></summary><dl style={{overflowWrap:"anywhere"}}>
          <dt><T>{"Installation ID"}</T></dt><dd><code>{result.installation_id}</code></dd>
          <dt><T>{"Local device ID"}</T></dt><dd><code>{result.device_id}</code></dd>
          <dt><T>{"Bootstrap"}</T></dt><dd><T>{result.bootstrap === "COMPLETE" ? "Baseline acknowledged" : "Owner-approved baseline required"}</T></dd>
          <dt><T>{"Retry status"}</T></dt><dd>{timestamp(result.retry_at,"No retry scheduled")}<T>{result.last_error ? ` · ${result.last_error.replaceAll("_"," ")}` : ""}</T></dd>
        </dl></details>
        <div className="purchase-table"><table>
          <thead><tr><th><T>{"Branch"}</T></th><th><T>{"Branch identity"}</T></th><th><T>{"Pending"}</T></th><th><T>{"Acknowledged"}</T></th><th><T>{"Failed"}</T></th><th><T>{"Conflicts"}</T></th><th><T>{"Last successful sync"}</T></th><th><T>{"Oldest unsynchronized"}</T></th></tr></thead>
          <tbody>{result.branches.map(branch => <tr key={branch.global_id}>
            <th scope="row">{branch.name} ({branch.code})</th><td><code>{branch.global_id}</code></td>
            <td>{branch.events.PENDING}</td><td>{branch.events.ACKNOWLEDGED}</td><td>{branch.events.FAILED}</td><td>{branch.events.CONFLICT}</td>
            <td>{timestamp(branch.last_successful_sync,"No acknowledgments")}</td><td>{timestamp(branch.oldest_unsynchronized)}</td>
          </tr>)}</tbody>
        </table></div>
        {result.branches.some(branch => branch.issues.length) && <div className="purchase-table"><table>
          <thead><tr><th><T>{"Branch"}</T></th><th><T>{"Event"}</T></th><th><T>{"Entity"}</T></th><th><T>{"Status"}</T></th><th><T>{"Reason"}</T></th><th><T>{"Attempts"}</T></th></tr></thead>
          <tbody>{result.branches.flatMap(branch => branch.issues.map(issue => <tr key={issue.event_id}>
            <th scope="row">{branch.code}</th><td><code>{issue.event_id}</code></td><td><code>{issue.entity_id}</code></td>
            <td><T>{issue.status}</T></td><td>{issue.last_error?.replaceAll("_"," ")}</td><td>{issue.retry_count}</td>
          </tr>))}</tbody>
        </table></div>}
      </>}
    </section>
  </div>;
}
