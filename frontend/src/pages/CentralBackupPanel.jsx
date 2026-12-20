// text-localized
import {T} from "../ui/Language";
import { environmentLabel } from "../business";
import { useCallback, useEffect, useState } from "react";
import centralOwnerApi from "../services/centralOwnerApi";
import { backupCreatedMessage, canCreateBackup } from "./backupRecoveryModel.js";

function localTime(value) {
  return value ? new Date(value).toLocaleString("en-PK", {timeZone: "Asia/Karachi"}) : "Not recorded";
}

function size(value) {
  if (value == null) return "Unavailable";
  const units = ["B", "KB", "MB", "GB", "TB"];
  let amount = value;
  let index = 0;
  while (amount >= 1024 && index < units.length - 1) {
    amount /= 1024;
    index += 1;
  }
  return `${amount.toFixed(index ? 1 : 0)} ${units[index]}`;
}

export default function CentralBackupPanel() {
  const [status, setStatus] = useState(null);
  const [settings, setSettings] = useState(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [notice, setNotice] = useState("");
  const [ownerUsername, setOwnerUsername] = useState("");
  const [ownerPassword, setOwnerPassword] = useState("");
  const [recoveryKey, setRecoveryKey] = useState("");
  const [recoveryKeyConfirmation, setRecoveryKeyConfirmation] = useState("");
  const [importBackupId, setImportBackupId] = useState("");
  const [importRecoveryKey, setImportRecoveryKey] = useState("");

  const refresh = useCallback(async () => {
    const response = await centralOwnerApi.get("/owner/backups");
    setStatus(response.data);
    setSettings({
      primary_directory: response.data.destination,
      secondary_directory: response.data.secondary_destination ?? "",
      interval_minutes: response.data.interval_minutes,
      ...response.data.retention,
    });
  }, []);

  useEffect(() => {
    refresh().catch(() => setError("Central backup status is unavailable."));
  }, [refresh]);

  const change = event => {
    const {name, value} = event.target;
    setSettings(current => ({...current, [name]: ["primary_directory", "secondary_directory"].includes(name) ? value : Number(value)}));
  };

  async function run(operation, success) {
    setBusy(true);
    setError("");
    setNotice("");
    try {
      const result = await operation();
      await refresh();
      setNotice(typeof success === "function" ? success(result) : success);
    } catch (failure) {
      if (failure.response?.status === 401) {
        window.dispatchEvent(new Event("central-owner-session-ended"));
      } else {
        setError("Central backup operation failed. Check the destination and available storage.");
      }
    } finally {
      setBusy(false);
    }
  }

  const setupEncryption = event => {
    event.preventDefault();
    run(async () => {
      const {data} = await centralOwnerApi.post("/owner/backups/encryption/setup", {
        username: ownerUsername, password: ownerPassword,
      });
      setRecoveryKey(data.recovery_key);
      setRecoveryKeyConfirmation("");
      setOwnerPassword("");
      return data;
    }, "Save the recovery key outside this computer before confirming it.");
  };

  const confirmEncryption = event => {
    event.preventDefault();
    run(async () => {
      await centralOwnerApi.post("/owner/backups/encryption/confirm", {
        recovery_key: recoveryKeyConfirmation,
      });
      setRecoveryKey("");
      setRecoveryKeyConfirmation("");
    }, "Central backup encryption and offline recovery key are confirmed.");
  };

  const resetEncryption = () => run(async () => {
    await centralOwnerApi.post("/owner/backups/encryption/reset", {
      username: ownerUsername, password: ownerPassword,
    });
    setOwnerPassword("");
  }, "Unconfirmed key removed. You can start setup again.");

  const importEncryptionKey = event => {
    event.preventDefault();
    run(async () => {
      await centralOwnerApi.post("/owner/backups/encryption/import", {
        backup_id: importBackupId, recovery_key: importRecoveryKey,
        username: ownerUsername, password: ownerPassword,
      });
      setImportRecoveryKey("");
      setOwnerPassword("");
    }, "Central recovery key imported on the host.");
  };

  if (!status || !settings) {
    return <section className="central-owner-panel">
      <h2><T>{"Central backup and recovery / مرکزی بیک اپ اور بحالی"}</T></h2>
      {error ? <p className="central-owner-error" role="alert"><T>{error}</T></p>
        : <p className="central-owner-loading" role="status"><T>{"Loading backup status…"}</T></p>}
    </section>;
  }

  return <section className="central-owner-panel" id="central-backups">
    <h2><T>{"Central backup and recovery / مرکزی بیک اپ اور بحالی"}</T></h2>
    <p><T>{"Database identity "}</T>{status.database_identity}<T>{" · Schema "}</T>{status.schema_version ?? "central service"} · {environmentLabel(status.environment)}</p>
    <div className="central-owner-branch-grid">
      <article className="central-owner-branch-card"><h3><T>{"Last verified backup"}</T></h3>
        <p>{localTime(status.last_successful_backup?.created_at)}</p>
        <p><T>{"Integrity: "}</T>{status.last_successful_backup?.integrity_status ?? "No successful backup"}<T>{" · Foreign-key violations: "}</T>{status.last_successful_backup?.foreign_key_violations ?? "Unknown"}</p>
        <p><T>{"Available storage: "}</T><T>{status.primary_available ? size(status.available_bytes) : "Destination unavailable"}</T></p>
        {status.insufficient_storage && <p className="central-owner-warning"><T>{"Free space may not fit the next verified backup."}</T></p>}
        <p><T>{"Next scheduled: "}</T>{localTime(status.next_scheduled_backup)}</p>
        <p><T>{"Latest recovery rehearsal: "}</T>{status.latest_recovery_rehearsal?.status ?? "Not run"}</p>
      </article>
      <article className="central-owner-branch-card"><h3><T>{"Backup destination"}</T></h3>
        <p>{status.destination}</p>
        <p><T>{status.secondary_directory ? status.secondary_available ? "Secondary destination available" : "Secondary destination unavailable; local copy preserved" : "No secondary destination configured"}</T></p>
        {status.overdue && <p className="central-owner-warning"><T>{"Central backup is overdue."}</T></p>}
        {status.last_failed_backup && <p className="central-owner-warning"><T>{"A recent backup attempt failed."}</T></p>}
        {!!status.corrupted_backups.length && <p className="central-owner-warning">{status.corrupted_backups.length}<T>{" backup(s) failed verification."}</T></p>}
      </article>
    </div>
    <article className="central-owner-branch-card">
      <h3><T>{"Encrypted central backups / خفیہ مرکزی بیک اپ"}</T></h3>
      {canCreateBackup(status)
        ? <p><T>{"AES-256-GCM encryption is active. Store the recovery key separately from this computer."}</T></p>
        : <p className="central-owner-warning"><T>{"Backups are disabled until an owner confirms an offline recovery key."}</T></p>}
      {status.encryption?.setup_pending && !recoveryKey
        ? <div>
          <p><T>{"The setup key is no longer visible. Reauthenticate to remove it and start setup again."}</T></p>
          <label><T>{"Owner username"}</T><input name="username" value={ownerUsername} onChange={event => setOwnerUsername(event.target.value)} required /></label>
          <label><T>{"Owner password"}</T><input type="password" value={ownerPassword}
            onChange={event => setOwnerPassword(event.target.value)} required /></label>
          <button type="button" className="central-owner-secondary" disabled={busy || !ownerUsername || !ownerPassword}
            onClick={resetEncryption}><T>{"Reset unconfirmed key / دوبارہ شروع کریں"}</T></button>
        </div>
        : recoveryKey
          ? <form onSubmit={confirmEncryption}>
            <p><T>{"Save the displayed key in the owner's approved offline password vault. It is shown only once."}</T></p>
            <output className="backup-recovery-key" aria-label="One-time central recovery key">{recoveryKey}</output>
            <label><T>{"Re-enter saved key"}</T><input type="password" autoComplete="off"
              value={recoveryKeyConfirmation} onChange={event => setRecoveryKeyConfirmation(event.target.value)}
              minLength={64} maxLength={64} required /></label>
            <button className="central-owner-secondary" disabled={busy || recoveryKeyConfirmation.length !== 64}><T>{"\r\n              Confirm saved key / تصدیق کریں"}</T></button>
          </form>
          : status.encryption?.recovery_key_confirmed && !status.encryption?.key_available
            ? <form onSubmit={importEncryptionKey}>
              <p><T>{"Re-enter the offline key from a verified encrypted backup to restore the host's protected key."}</T></p>
              <label><T>{"Verified backup"}</T><select value={importBackupId} onChange={event => setImportBackupId(event.target.value)} required>
                <option value=""><T>{"Select backup"}</T></option>
                {status.backup_history.filter(item =>
                  ["SUCCESS", "UNVERIFIED"].includes(item.status) && item.encrypted).map(item =>
                  <option key={item.backup_id} value={item.backup_id}>
                    {localTime(item.created_at)} · {item.backup_id}
                  </option>)}
              </select></label>
              <label><T>{"Offline recovery key"}</T><input type="password" autoComplete="off" value={importRecoveryKey}
                onChange={event => setImportRecoveryKey(event.target.value)} minLength={64} maxLength={64} required /></label>
              <label><T>{"Owner username"}</T><input name="username" value={ownerUsername} onChange={event => setOwnerUsername(event.target.value)} required /></label>
              <label><T>{"Owner password"}</T><input type="password" value={ownerPassword}
                onChange={event => setOwnerPassword(event.target.value)} required /></label>
              <button className="central-owner-secondary" disabled={busy || importRecoveryKey.length !== 64 || !importBackupId}><T>{"\r\n                Import recovery key / کلید درآمد کریں"}</T></button>
            </form>
            : !canCreateBackup(status) && <form onSubmit={setupEncryption}>
              <label><T>{"Owner username"}</T><input name="username" value={ownerUsername} onChange={event => setOwnerUsername(event.target.value)} required /></label>
              <label><T>{"Owner password"}</T><input type="password" value={ownerPassword}
                onChange={event => setOwnerPassword(event.target.value)} required /></label>
              <button className="central-owner-secondary" disabled={busy || !ownerUsername || !ownerPassword}><T>{"\r\n                Set up encryption / خفیہ کاری شروع کریں"}</T></button>
            </form>}
    </article>
    {error && <p className="central-owner-error" role="alert"><T>{error}</T></p>}
    {notice && <p className="central-owner-good" role="status"><T>{notice}</T></p>}
    <form className="central-owner-filters" onSubmit={event => {
      event.preventDefault();
      run(() => centralOwnerApi.put("/owner/backups/settings", {
        ...settings, secondary_directory: settings.secondary_directory || null,
      }), "Central backup settings saved.");
    }}>
      <label><T>{"Primary destination"}</T><input name="primary_directory" value={settings.primary_directory} onChange={change} required /></label>
      <label><T>{"Optional secondary destination"}</T><input name="secondary_directory" value={settings.secondary_directory} onChange={change} /></label>
      <label><T>{"Frequency in minutes"}</T><input type="number" name="interval_minutes" min="60" max="10080" value={settings.interval_minutes} onChange={change} required /></label>
      <label><T>{"Daily days"}</T><input type="number" name="daily_days" min="1" max="3650" value={settings.daily_days} onChange={change} required /></label>
      <label><T>{"Weekly weeks"}</T><input type="number" name="weekly_weeks" min="1" max="520" value={settings.weekly_weeks} onChange={change} required /></label>
      <label><T>{"Monthly months"}</T><input type="number" name="monthly_months" min="1" max="120" value={settings.monthly_months} onChange={change} required /></label>
      <button className="central-owner-secondary" disabled={busy}><T>{"Save settings / محفوظ کریں"}</T></button>
      <button type="button" className="central-owner-primary" disabled={busy || !canCreateBackup(status)} onClick={() =>
        run(async () => {
          const {data} = await centralOwnerApi.post("/owner/backups");
          return data;
        }, data => `${backupCreatedMessage(data)} ${localTime(data.created_at)}`)}>
        <T>{busy ? "Working…" : "Create central backup / بیک اپ بنائیں"}</T>
      </button>
    </form>
    <div className="central-owner-table-wrap"><table>
      <thead><tr><th><T>{"Created"}</T></th><th><T>{"Branch"}</T></th><th><T>{"Size"}</T></th><th><T>{"Integrity / foreign keys"}</T></th><th><T>{"Reconciliation"}</T></th><th><T>{"Destination"}</T></th><th><T>{"Recovery"}</T></th></tr></thead>
      <tbody>{status.backup_history.map(item => <tr key={item.backup_id}>
        <td>{localTime(item.created_at)} · <T>{item.status}</T></td><td>{item.branch} · {environmentLabel(item.environment)}</td>
        <td>{size(item.bytes)}</td><td>{item.integrity_status} / {item.foreign_key_violations ?? "Unknown"}</td>
        <td><T>{item.financial_reconciliation?.available
          ? item.financial_reconciliation.matches ? "Match" : "Mismatch" : "Not available"}</T></td>
        <td>{item.secondary_status}</td>
        <td>{item.status === "SUCCESS" && <button className="central-owner-secondary" disabled={busy} onClick={() =>
          run(() => centralOwnerApi.post(`/owner/backups/${item.backup_id}/rehearse`), "Recovery rehearsal passed; no database was replaced.")}><T>{"\r\n          Rehearse"}</T></button>}</td>
      </tr>)}</tbody>
    </table></div>
    <p className="central-owner-muted"><T>{"Live restore is an offline operation using the verified branch histories; this dashboard does not replace the central database."}</T></p>
  </section>;
}
