// text-localized
import {T} from "../ui/Language";
import { useState } from "react";
import { useOutletContext } from "react-router-dom";
import BarcodeInput from "../components/BarcodeInput";
import api from "../services/api";
import { business } from "../business";
import {
  DEFAULT_HARDWARE_SETTINGS, loadHardwareSettings, saveHardwareSettings, validateScaleReading
} from "../hardwareSettings.js";
import "./HardwareSettings.css";

const previewTime = new Intl.DateTimeFormat("en-PK", {
  dateStyle: "medium", timeStyle: "short", timeZone: "Asia/Karachi"
});

function initialHardwareConfiguration(branch) {
  try { return { settings: loadHardwareSettings(branch), error: "" }; }
  catch (failure) {
    return {
      settings: DEFAULT_HARDWARE_SETTINGS,
      error: failure instanceof SyntaxError
        ? "Saved hardware settings could not be read. Save valid settings to replace them."
        : failure.message || "Hardware settings could not be loaded.",
    };
  }
}

export default function HardwareSettings() {
  const employee = useOutletContext();
  const branch = api.defaults.headers.common["X-Branch-Id"];
  const branchName = employee.branches.find(item => String(item.id) === String(branch))?.name || "Active branch";
  const [initialConfiguration] = useState(() => initialHardwareConfiguration(branch));
  const [settings, setSettings] = useState(initialConfiguration.settings);
  const [scannerTest, setScannerTest] = useState("");
  const [scannerResult, setScannerResult] = useState("");
  const [scaleValue, setScaleValue] = useState("");
  const [scaleUnit, setScaleUnit] = useState("kg");
  const [scaleStable, setScaleStable] = useState(false);
  const [scaleResult, setScaleResult] = useState("");
  const [drawerReason, setDrawerReason] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState(initialConfiguration.error);
  const [notice, setNotice] = useState("");
  const [previewDate] = useState(() => new Date());

  function update(key, value) {
    setSettings(current => ({ ...current, [key]: value }));
    setNotice("");
  }

  function save(event) {
    event.preventDefault();
    setError("");
    setNotice("");
    try {
      saveHardwareSettings(branch, settings);
      setNotice("Hardware settings saved on this workstation for this branch.");
    } catch (failure) {
      setError(failure.message || "Hardware settings could not be saved.");
    }
  }

  function printPreview() {
    setError("");
    try {
      window.print();
    } catch {
      setError("The browser could not open the Windows print dialog. No sale was changed.");
    }
  }

  async function recordManualDrawerOpening() {
    if (!drawerReason.trim() || busy) return;
    setBusy(true);
    setError("");
    setNotice("");
    try {
      const { data } = await api.post("/hardware/drawer-openings/manual", {
        reason: drawerReason.trim(),
      }, { timeout: 10000 });
      setDrawerReason("");
      setNotice(data.message);
    } catch (failure) {
      setError(failure.response?.data?.error?.message
        || "The manual drawer opening could not be recorded.");
    } finally {
      setBusy(false);
    }
  }

  if (employee?.role !== "OWNER") {
    return <p className="hardware-error" role="alert"><T>{"Owner permission is required. / صرف مالک کے لیے"}</T></p>;
  }

  const paperClass = settings.receiptPaperWidth === "a4" ? "a4" : settings.receiptPaperWidth;
  return <section className="hardware-page">
    <header className="hardware-heading">
      <div><p><T>{"Owner-authorized · مالک کی اجازت"}</T></p><h1><T>{"Hardware settings / ہارڈویئر ترتیبات"}</T></h1></div>
      <span>{branchName}</span>
    </header>
    {error && <p className="hardware-error" role="alert"><T>{error}</T></p>}
    {notice && <p className="hardware-notice" role="status"><T>{notice}</T></p>}

    <form className="hardware-panel" onSubmit={save}>
      <h2><T>{"Scanner and receipt preferences"}</T></h2>
      <div className="hardware-fields">
        <label><T>{"Barcode scan terminator\r\n          "}</T><select value={settings.scannerTerminator} onChange={event => update("scannerTerminator", event.target.value)}>
            <option value="enter"><T>{"Enter"}</T></option><option value="tab"><T>{"Tab"}</T></option>
          </select>
        </label>
        <label><T>{"Receipt layout\r\n          "}</T><select value={settings.receiptPaperWidth} onChange={event => update("receiptPaperWidth", event.target.value)}>
            <option value="58"><T>{"58 mm"}</T></option><option value="80"><T>{"80 mm"}</T></option><option value="a4"><T>{"A4"}</T></option>
          </select>
        </label>
        <label><T>{"Preferred Windows printer (reference only)\r\n          "}</T><input value={settings.preferredPrinter} maxLength={120}
            onChange={event => update("preferredPrinter", event.target.value)}
            placeholder="Choose the installed printer in the print dialog" />
        </label>
      </div>
      <p><T>{"Standard USB keyboard/HID scanners need no driver. The scanner types into the focused barcode field.\r\n        Windows-installed printers are selected in the browser print dialog; this app cannot query or force a printer."}</T></p>
      <button className="primary-btn" type="submit"><T>{"Save hardware settings"}</T></button>
    </form>

    <details className="hardware-panel" aria-labelledby="hardware-diagnostics-title">
      <summary id="hardware-diagnostics-title"><T>{"Equipment diagnostics"}</T></summary>
      <label><T>{"Scanner input test\r\n        "}</T><BarcodeInput value={scannerTest} onChange={event => setScannerTest(event.target.value)}
          onScan={value => { setScannerResult(value); setScannerTest(""); }} acceptTab={settings.scannerTerminator === "tab"} />
      </label>
      {scannerResult && <p role="status"><T>{"Last scan: "}</T><code>{scannerResult}</code></p>}
      <p><T>{"Test with a physical scanner when available. Diagnostics here simulate keyboard/HID input only."}</T></p>
      <label><T>{"Scale reading test\r\n        "}</T><span className="hardware-fields">
          <input inputMode="decimal" value={scaleValue} onChange={event => setScaleValue(event.target.value)}
            aria-label="Scale test weight" placeholder="Weight" />
          <select value={scaleUnit} onChange={event => setScaleUnit(event.target.value)} aria-label="Scale test unit">
            <option value="kg"><T>{"kg"}</T></option><option value="gram"><T>{"gram"}</T></option>
          </select>
          <span><input type="checkbox" checked={scaleStable} onChange={event => setScaleStable(event.target.checked)} /><T>{"\r\n            Stable reading"}</T></span>
          <button type="button" className="secondary-btn" onClick={() => {
            const result = validateScaleReading(scaleValue, scaleUnit, scaleStable);
            setScaleResult(result.valid ? `Valid simulated reading: ${result.value} ${result.unit}` : result.message);
          }}><T>{"Validate simulated reading"}</T></button>
        </span>
      </label>
      {scaleResult && <p role="status">{scaleResult}</p>}
      <p><T>{"No scale is connected by this application. Manual quantity and weight entry remains the default."}</T></p>
      <p><T>{"Printer status, paper-out state, and cash-drawer connectivity are not exposed by standard browser printing."}</T></p>
    </details>

    <section className="hardware-print-panel hardware-panel">
      <div className="hardware-preview-toolbar">
        <h2><T>{"Receipt preview"}</T></h2>
        <button type="button" className="secondary-btn" onClick={printPreview}><T>{"Print test preview"}</T></button>
      </div>
      <article className={`hardware-receipt hardware-receipt--${paperClass}`} lang="en">
        <h3>{business.name}</h3>
        <p lang="ur" dir="rtl">{business.nameUrdu}</p>
        <p>{branchName}<br /><T>{"PREVIEW ONLY"}</T><br /><T>{"\r\n          Cashier: "}</T>{employee.full_name}<br />{previewTime.format(previewDate)}</p>
        <ul><li><strong><T>{"Sample product / نمونہ"}</T></strong><span><T>{"1 packet × PKR 100.00"}</T></span><b><T>{"PKR 100.00"}</T></b></li></ul>
        <dl><dt><T>{"Total"}</T></dt><dd><T>{"PKR 100.00"}</T></dd><dt><T>{"Payment method"}</T></dt><dd><T>{"Cash"}</T></dd>
          <dt><T>{"Cash received"}</T></dt><dd><T>{"PKR 100.00"}</T></dd><dt><T>{"Change"}</T></dt><dd><T>{"PKR 0.00"}</T></dd></dl>
        <p><T>{"Preview only — no sale recorded."}</T></p>
      </article>
    </section>

    <details className="hardware-panel">
      <summary><T>{"Cash drawer — manual only"}</T></summary>
      <p><T>{"No drawer command is sent. If an authorized owner physically opens a connected drawer with its key,\r\n        record that event here. No printer pulse or undocumented device command is used."}</T></p>
      <label><T>{"Reason for manual opening"}</T><input value={drawerReason} maxLength={200}
        onChange={event => setDrawerReason(event.target.value)} /></label>
      <button type="button" className="secondary-btn" disabled={!drawerReason.trim() || busy}
        onClick={() => {
          if (window.confirm("Record that you manually opened the cash drawer? This does not open it.")) {
            recordManualDrawerOpening();
          }
        }}><T>{busy ? "Recording…" : "Record manual drawer opening"}</T></button>
    </details>
  </section>;
}
