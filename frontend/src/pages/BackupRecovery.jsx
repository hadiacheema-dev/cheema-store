// text-localized
import {T} from "../ui/Language";
import { environmentLabel } from "../business";
import { useCallback, useEffect, useState } from "react";
import { useOutletContext } from "react-router-dom";
import api from "../services/api";
import { backupCreatedMessage, canCreateBackup, backupNeedsAttention } from "./backupRecoveryModel.js";
import "./BackupRecovery.css";

const initialSettings = {
  primary_directory: "",
  secondary_directory: "",
  interval_minutes: 1440,
  daily_days: 30,
  weekly_weeks: 12,
  monthly_months: 12,
};

function displayTime(value) {
  return value ? new Date(value).toLocaleString("en-PK", { timeZone: "Asia/Karachi" }) : "Not recorded";
}

function displaySize(value) {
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

const backupWarnings = {
  BACKUP_IN_PROGRESS: "A backup is already running.",
  INSUFFICIENT_STORAGE: "The backup destination needs more free space.",
  BACKUP_FAILED: "Check that the destination is connected and writable.",
};

export default function BackupRecovery() {
  const employee = useOutletContext();
  const [status, setStatus] = useState(null);
  const [settings, setSettings] = useState(initialSettings);
  const [busy, setBusy] = useState(false);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState("");
  const [notice, setNotice] = useState("");
  const [ownerUsername, setOwnerUsername] = useState("");
  const [ownerPassword, setOwnerPassword] = useState("");
  const [recoveryKey, setRecoveryKey] = useState("");
  const [recoveryKeyConfirmation, setRecoveryKeyConfirmation] = useState("");
  const [importBackupId, setImportBackupId] = useState("");
  const [importRecoveryKey, setImportRecoveryKey] = useState("");

  const refresh = useCallback(async () => {
    const response = await api.get("/owner/backups");
    setStatus(response.data);
    setSettings({
      primary_directory: response.data.destination,
      secondary_directory: response.data.secondary_destination ?? "",
      interval_minutes: response.data.interval_minutes,
      ...response.data.retention,
    });
  }, []);

  useEffect(() => {
    let active = true;
    api.get("/owner/backups")
      .then(({ data }) => {
        if (!active) return;
        setStatus(data);
        setSettings({
          primary_directory: data.destination,
          secondary_directory: data.secondary_destination ?? "",
          interval_minutes: data.interval_minutes,
          ...data.retention,
        });
      })
      .catch(() => { if (active) setError("Backup status is unavailable. Try again when the local service is ready."); })
      .finally(() => { if (active) setLoading(false); });
    return () => { active = false; };
  }, []);

  const change = event => {
    const { name, value } = event.target;
    setSettings(current => ({ ...current, [name]: ["primary_directory", "secondary_directory"].includes(name) ? value : Number(value) }));
  };

  const run = async action => {
    setBusy(true);
    setError("");
    setNotice("");
    try {
      await action();
      await refresh();
    } catch (failure) {
      const code = failure.response?.data?.error?.code;
      setError(backupWarnings[code] ?? "Check the backup destination and try again.");
    } finally {
      setBusy(false);
    }
  };

  const save = event => {
    event.preventDefault();
    run(async () => {
      await api.put("/owner/backups/settings", {
        ...settings,
        secondary_directory: settings.secondary_directory || null,
      });
      setNotice("Backup settings saved. / بیک اپ کی ترتیبات محفوظ ہو گئیں۔");
    });
  };

  const create = () => run(async () => {
    const { data } = await api.post("/owner/backups");
    setNotice(`${backupCreatedMessage(data)} ${displayTime(data.created_at)}`);
  });

  const setupEncryption = event => {
    event.preventDefault();
    run(async () => {
      const { data } = await api.post("/owner/backups/encryption/setup", {
        username: ownerUsername, password: ownerPassword,
      });
      setRecoveryKey(data.recovery_key);
      setRecoveryKeyConfirmation("");
      setOwnerPassword("");
      setNotice("Save this recovery key outside this computer before confirming it. / بحالی کی کلید محفوظ کریں۔");
    });
  };

  const confirmEncryption = event => {
    event.preventDefault();
    run(async () => {
      await api.post("/owner/backups/encryption/confirm", {
        recovery_key: recoveryKeyConfirmation,
      });
      setRecoveryKey("");
      setRecoveryKeyConfirmation("");
      setNotice("Backup encryption and offline recovery key are confirmed. / خفیہ کاری کی تصدیق ہو گئی۔");
    });
  };

  const resetEncryption = () => run(async () => {
    await api.post("/owner/backups/encryption/reset", {
      username: ownerUsername, password: ownerPassword,
    });
    setRecoveryKey("");
    setRecoveryKeyConfirmation("");
    setOwnerPassword("");
    setNotice("Unconfirmed key removed. You can start setup again. / غیر مصدقہ کلید ہٹا دی گئی۔");
  });

  const importEncryptionKey = event => {
    event.preventDefault();
    run(async () => {
      await api.post("/owner/backups/encryption/import", {
        backup_id: importBackupId, recovery_key: importRecoveryKey,
        username: ownerUsername, password: ownerPassword,
      });
      setImportRecoveryKey("");
      setOwnerPassword("");
      setNotice("The selected backup recovery key was securely imported for this Windows user.");
    });
  };

  const rehearse = backupId => run(async () => {
    const { data } = await api.post(`/owner/backups/${backupId}/rehearse`);
    setNotice(`Recovery rehearsal passed in ${data.duration_ms} ms. No working database was changed.`);
  });

  if (employee?.role !== "OWNER") {
    return <p className="backup-error" role="alert"><T>{"Owner permission is required. / صرف مالک کے لیے"}</T></p>;
  }

  return <section className="backup-page" aria-labelledby="backup-title">
    <header className="backup-heading">
      <div>
        <p><T>{"Data protection · ڈیٹا کی حفاظت"}</T></p>
        <h1 id="backup-title"><T>{"Backup and Recovery"}</T></h1>
      </div>
      <button className="primary-btn" type="button"
        disabled={busy || loading || !canCreateBackup(status)} onClick={create}>
        <T>{busy ? "Working…" : "Create Backup / بیک اپ بنائیں"}</T>
      </button>
    </header>
    {error && <p className="backup-error" role="alert"><T>{error}</T></p>}
    {notice && <p className="backup-notice" role="status"><T>{notice}</T></p>}
    {loading && <p role="status"><T>{"Loading backup status…"}</T></p>}
    {status && <>
      <div className="backup-primary">
        <article><span><T>{"Last successful backup"}</T></span><strong>{displayTime(status.last_successful_backup?.created_at)}</strong></article>
        <article><span><T>{"Backup status"}</T></span><strong><T>{!canCreateBackup(status) ? "Owner setup required" : backupNeedsAttention(status) ? "Attention needed" : "Ready"}</T></strong></article>
        <article><span><T>{"Backup location"}</T></span><strong>{status.destination || "Not recorded"}</strong></article>
      </div>
      <details className="backup-settings"><summary><T>{"Recovery instructions"}</T></summary>
        <ol><li><T>{"Keep a verified backup and its offline recovery key in separate safe places."}</T></li>
          <li><T>{"Ask the owner to stop the service before restoring. Use the approved offline recovery guide supplied with the release."}</T></li>
          <li><T>{"Owner reauthentication, a safety backup and financial verification are required. Check branch synchronization before reopening."}</T></li></ol>
      </details>
      <details className="backup-settings" aria-labelledby="backup-encryption-title" open={!canCreateBackup(status) || Boolean(recoveryKey)}>
        <summary id="backup-encryption-title"><T>{"Encrypted backups / خفیہ بیک اپ"}</T></summary>
        {canCreateBackup(status)
          ? <p role="status"><T>{"AES-256-GCM encryption is active. Store the recovery key separately from this computer."}</T></p>
          : <p role="alert"><T>{"Backups are disabled until an owner confirms an offline recovery key. Do not lose that key."}</T></p>}
        {status.encryption?.setup_pending && !recoveryKey
          ? <div>
            <p><T>{"The setup key was not retained by this page. Reauthenticate to discard this unconfirmed key and start again."}</T></p>
            <label><T>{"Owner username"}</T><input name="username" value={ownerUsername} onChange={event => setOwnerUsername(event.target.value)} required /></label>
            <label><T>{"Owner password"}</T><input type="password" value={ownerPassword}
              onChange={event => setOwnerPassword(event.target.value)} required /></label>
            <button className="secondary-btn" type="button" disabled={busy || !ownerUsername || !ownerPassword}
              onClick={resetEncryption}><T>{"Reset unconfirmed key / دوبارہ شروع کریں"}</T></button>
          </div>
          : recoveryKey
            ? <form onSubmit={confirmEncryption}>
              <p><T>{"Copy this key to the owner's approved offline password vault. It is shown only once and cannot be recovered from this page."}</T></p>
              <output className="backup-recovery-key" aria-label="One-time backup recovery key">{recoveryKey}</output>
              <label><T>{"Re-enter saved key"}</T><input type="password" autoComplete="off"
                value={recoveryKeyConfirmation}
                onChange={event => setRecoveryKeyConfirmation(event.target.value)} minLength={64} maxLength={64} required /></label>
              <button className="secondary-btn" type="submit"
                disabled={busy || recoveryKeyConfirmation.length !== 64}><T>{"Confirm saved key / تصدیق کریں"}</T></button>
            </form>
            : status.encryption?.recovery_key_confirmed && !status.encryption?.key_available
              ? <form onSubmit={importEncryptionKey}>
                <p><T>{"The local Windows-protected key is unavailable. Re-enter the offline key from a verified encrypted backup to restore access."}</T></p>
                <label><T>{"Verified backup"}</T><select value={importBackupId}
                  onChange={event => setImportBackupId(event.target.value)} required>
                  <option value=""><T>{"Select backup"}</T></option>
                  {status.backup_history.filter(item =>
                    ["SUCCESS", "UNVERIFIED"].includes(item.status) && item.encrypted).map(item =>
                    <option key={item.backup_id} value={item.backup_id}>
                      {item.branch} · {displayTime(item.created_at)} · {item.backup_id}
                    </option>)}
                </select></label>
                <label><T>{"Offline recovery key"}</T><input type="password" autoComplete="off"
                  value={importRecoveryKey}
                  onChange={event => setImportRecoveryKey(event.target.value)} minLength={64} maxLength={64} required /></label>
                <label><T>{"Owner username"}</T><input name="username" value={ownerUsername}
                  onChange={event => setOwnerUsername(event.target.value)} autoComplete="username" required /></label>
                <label><T>{"Owner password"}</T><input type="password" value={ownerPassword}
                  onChange={event => setOwnerPassword(event.target.value)} autoComplete="current-password" required /></label>
                <button className="secondary-btn" type="submit"
                  disabled={busy || importRecoveryKey.length !== 64 || !importBackupId}><T>{"Import recovery key / کلید درآمد کریں"}</T></button>
              </form>
              : !canCreateBackup(status) && <form onSubmit={setupEncryption}>
              <label><T>{"Owner username"}</T><input name="username" value={ownerUsername}
                onChange={event => setOwnerUsername(event.target.value)} autoComplete="username" required /></label>
              <label><T>{"Owner password"}</T><input type="password" value={ownerPassword}
                onChange={event => setOwnerPassword(event.target.value)} autoComplete="current-password" required /></label>
              <button className="secondary-btn" type="submit"
                disabled={busy || !ownerUsername || !ownerPassword}><T>{"Set up encryption / خفیہ کاری شروع کریں"}</T></button>
            </form>}
      </details>
      <details className="backup-settings"><summary><T>Backup details</T></summary><div className="backup-summary">
        <article><span><T>{"Last successful backup"}</T></span><strong>{displayTime(status.last_successful_backup?.created_at)}</strong></article>
        <article><span><T>{"Next backup due"}</T></span><strong>{displayTime(status.next_scheduled_backup)}</strong></article>
        <article><span><T>{"Database / branch"}</T></span><strong>{status.database_kind} · {status.branch}</strong></article>
        <article><span><T>{"Verified available storage"}</T></span><strong><T>{status.primary_available ? displaySize(status.available_bytes) : "Destination unavailable"}</T></strong></article>
        <article><span><T>{"Last successful recovery rehearsal"}</T></span><strong>
          <T>{status.latest_successful_rehearsal
            ? `${displayTime(status.latest_successful_rehearsal.completed_at)} · ${status.latest_successful_rehearsal.duration_ms} ms`
            : "Not yet run"}</T></strong></article>
        <article><span><T>{"Integrity / foreign keys"}</T></span><strong><T>{status.last_successful_backup
          ? `${status.last_successful_backup.integrity_status} / ${status.last_successful_backup.foreign_key_violations ?? "unknown"}`
          : "No verified backup"}</T></strong></article>
      </div></details>
      {backupNeedsAttention(status) &&
        <div className="backup-warning" role="status">
          {!status.primary_available && <p><T>{"Primary destination is unavailable."}</T></p>}
          {status.overdue && <p><T>{"Backup is overdue. / بیک اپ مقررہ وقت سے زیادہ پرانا ہے۔"}</T></p>}
          {status.last_failed_backup && <p><T>{"A recent backup attempt failed. / حالیہ بیک اپ ناکام ہوا۔"}</T></p>}
          {status.corrupted_backups.length > 0 && <p>{status.corrupted_backups.length}<T>{" backup file(s) failed verification. / بیک اپ کی تصدیق ناکام ہوئی۔"}</T></p>}
          {status.secondary_backup_problem &&
            <p><T>{"Secondary destination is unavailable; the local backup remains preserved. / ثانوی مقام دستیاب نہیں۔"}</T></p>}
          {status.insufficient_storage && <p><T>{"Free space may not fit the next verified backup. / دستیاب جگہ اگلے بیک اپ کے لیے ناکافی ہو سکتی ہے۔"}</T></p>}
          {status.latest_recovery_rehearsal?.status === "FAILED" && <p><T>{"The latest recovery rehearsal failed. / حالیہ بحالی کی مشق ناکام ہوئی۔"}</T></p>}
        </div>}
      <details className="backup-settings"><summary><T>{"Backup schedule and storage settings"}</T></summary><form className="backup-settings" onSubmit={save}>
        <h2><T>{"Schedule and retention / شیڈول اور محفوظ رکھنے کی مدت"}</T></h2>
        <label><T>{"Primary backup destination"}</T><input name="primary_directory" value={settings.primary_directory}
          onChange={change} maxLength={1024} required /></label>
        <label><T>{"External / secondary destination (optional)"}</T><input name="secondary_directory"
          value={settings.secondary_directory} onChange={change} maxLength={1024} /></label>
        <div className="backup-settings-grid">
          <label><T>{"Frequency (minutes)"}</T><input type="number" name="interval_minutes" min="60" max="10080"
            value={settings.interval_minutes} onChange={change} required /></label>
          <label><T>{"Daily copies (days)"}</T><input type="number" name="daily_days" min="1" max="3650"
            value={settings.daily_days} onChange={change} required /></label>
          <label><T>{"Weekly copies (weeks)"}</T><input type="number" name="weekly_weeks" min="1" max="520"
            value={settings.weekly_weeks} onChange={change} required /></label>
          <label><T>{"Monthly copies (months)"}</T><input type="number" name="monthly_months" min="1" max="120"
            value={settings.monthly_months} onChange={change} required /></label>
        </div>
        <p><T>{"Install the Windows backup task to run scheduled backups with the app closed."}</T></p>
        <p><T>{"Protected manual and migration safety backups are not removed by retention."}</T></p>
        <button className="secondary-btn" type="submit" disabled={busy}><T>{"Save settings / محفوظ کریں"}</T></button>
      </form></details>
      <details className="backup-history" aria-labelledby="backup-history-title">
        <summary id="backup-history-title"><T>{"Backup history / بیک اپ کی تاریخ"}</T></summary>
        {status.backup_history.length ? <div className="backup-table-wrap"><table>
          <thead><tr><th><T>{"Created"}</T></th><th><T>{"Branch"}</T></th><th><T>{"Size"}</T></th><th><T>{"Integrity / FKs"}</T></th><th><T>{"Reconciliation"}</T></th><th><T>{"Destination"}</T></th><th><T>{"Recovery"}</T></th></tr></thead>
          <tbody>{status.backup_history.map(item => <tr key={item.backup_id}>
            <td>{displayTime(item.created_at)}<small><T>{item.status === "FAILED" ? " · Failed" : item.protected ? " · Protected" : ""}</T></small></td>
            <td>{item.branch} · {environmentLabel(item.environment)}</td>
            <td>{displaySize(item.bytes)}</td>
            <td>{item.integrity_status} / {item.foreign_key_violations ?? "—"}</td>
            <td><T>{item.financial_reconciliation?.available
              ? item.financial_reconciliation.matches ? "Match" : "Mismatch"
              : "Not available"}</T></td>
            <td><T>{item.secondary_status === "SUCCESS" ? "Primary + secondary" :
              item.secondary_status === "UNAVAILABLE" ? "Primary only · secondary warning" : "Primary"}</T></td>
            <td>{item.status === "SUCCESS" && <button type="button" className="text-button"
              disabled={busy} onClick={() => rehearse(item.backup_id)}><T>{"Rehearse restore"}</T></button>}</td>
          </tr>)}</tbody>
        </table></div> : <p><T>{"No backups recorded yet."}</T></p>}
      </details>
      <p className="backup-recovery-note"><T>{"A real restore requires the service to be stopped, owner reauthentication, a verified pre-restore backup, and synchronization reconciliation. Use the documented offline recovery command; this page never replaces the live database."}</T></p>
    </>}
  </section>;
}
