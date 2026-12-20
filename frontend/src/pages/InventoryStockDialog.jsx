// text-localized
import {T} from "../ui/Language";
import { useCallback,useEffect, useRef, useState } from "react";
import { X } from "lucide-react";
import api from "../services/api";
import { formatQuantity } from "./inventoryPresentation";
import { inventoryFailure } from "./inventoryValidation";

const pakistanTime = new Intl.DateTimeFormat("en-PK", {
  timeZone: "Asia/Karachi", dateStyle: "medium", timeStyle: "short"
});
const titles = {
  adjust: ["Adjust Stock", "اسٹاک میں تبدیلی"],
  history: ["Stock History", "اسٹاک کی تاریخ"],
  archive: ["Archive Product", "آرکائیو کریں"],
  restore: ["Restore Product", "بحال کریں"]
};
const maximum = 999_999_999_999;
const adjustmentReasons = [
  ["Stock count correction", "اسٹاک گنتی کی درستی"],
  ["Opening balance correction", "ابتدائی اسٹاک کی درستی"],
  ["Data entry correction", "اندراج کی درستی"]
];

function thousandths(text) {
  const match = /^(\d{1,9})(?:\.(\d{1,3}))?$/.exec(String(text).trim());
  return match ? Number(match[1]) * 1000 + Number((match[2] ?? "").padEnd(3, "0")) : null;
}

export default function InventoryStockDialog({ mode, product, onClose, onChanged }) {
  const dialog = useRef(null);
  const lock = useRef(false);
  const operation = useRef(null);
  const [current, setCurrent] = useState(product.stock_quantity);
  const [direction, setDirection] = useState("increase");
  const [quantity, setQuantity] = useState("");
  const [reasonChoice, setReasonChoice] = useState("");
  const [customReason, setCustomReason] = useState("");
  const [notes, setNotes] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState(null);
  const [moves, setMoves] = useState([]);
  const [cursor, setCursor] = useState(null);
  const [historyReady, setHistoryReady] = useState(false);
  const path = `/products/${product.id}`;
  const reason = reasonChoice === "other" ? customReason : reasonChoice;
  const amount = thousandths(quantity);
  const packaged = product.product_type === "PACKAGED";
  const preview = amount === null ? null : thousandths(current) + (direction === "increase" ? amount : -amount);
  const valid = amount > 0 && (!packaged || amount % 1000 === 0) && preview >= 0 && preview <= maximum;

  useEffect(() => {
    const element = dialog.current;
    element.showModal();
    return () => element.close();
  }, []);

  const loadHistory = useCallback(async (before, signal) => {
    setBusy(true);
    setError(null);
    try {
      const { data } = await api.get(path + "/stock-movements", {
        params: { before_id: before }, signal, timeout: 10000
      });
      if (signal?.aborted) return;
      setMoves(previous => before ? [...previous, ...data.movements] : data.movements);
      setCursor(data.next_before_id);
      setHistoryReady(true);
    } catch (failure) {
      if (!signal?.aborted) setError(inventoryFailure(failure, "load").text);
    } finally {
      if (!signal?.aborted) setBusy(false);
    }
  }, [path]);

  useEffect(() => {
    if (mode !== "history") return;
    const controller = new AbortController();
    loadHistory(null, controller.signal);
    return () => controller.abort();
  }, [mode, path, loadHistory]);

  async function submit(event) {
    event.preventDefault();
    if (lock.current) return;
    if (mode === "adjust" && (!valid || !reason.trim())) {
      setError(!reason.trim()
        ? "Enter a reason. / وجہ درج کریں۔"
        : "Enter a positive quantity that leaves valid stock. Packages must be whole. / درست مقدار درج کریں۔");
      return;
    }
    lock.current = true;
    setBusy(true);
    setError(null);
    try {
      const options = { timeout: 10000 };
      if (mode === "adjust") {
        const payload = {
          direction, quantity: quantity.trim(), unit: product.unit, expected_stock: current,
          reason: reason.trim(), notes: notes.trim() || null
        };
        const signature = JSON.stringify(payload);
        if (operation.current?.signature !== signature) {
          operation.current = { signature, id: crypto.randomUUID() };
        }
        const { data } = await api.post(path + "/stock-adjustments", {
          ...payload, operation_id: operation.current.id
        }, options);
        onChanged(data.product, mode);
      } else if (mode === "archive") {
        await api.delete(path, options);
        onChanged(product, mode);
      } else {
        const { data } = await api.post(path + "/restore", null, options);
        onChanged(data, mode);
      }
    } catch (failure) {
      const code = failure.response?.data?.error?.code;
      if (code === "stock_changed") {
        try {
          const { data } = await api.get(path, { timeout: 10000 });
          setCurrent(data.stock_quantity);
          setError("Stock changed. Review the refreshed quantity before saving. / نئی مقدار چیک کریں۔");
        } catch (refreshFailure) {
          setError(inventoryFailure(refreshFailure, "load").text);
        }
      } else if (code === "archive_stock_remaining") {
        setError("Adjust stock to zero with a reason before archiving. / پہلے اسٹاک صفر کریں۔");
      } else if (code === "stock_controls_disabled") {
        setError("Stock controls are disabled on this server. / اسٹاک کی تبدیلی بند ہے۔");
      } else {
        setError(inventoryFailure(failure, "save").text);
      }
    } finally {
      lock.current = false;
      setBusy(false);
    }
  }

  return (
    <dialog ref={dialog} className="inv-dialog" aria-labelledby="stock-dialog-title" onCancel={event => {
      event.preventDefault();
      if (!lock.current) onClose();
    }}>
      <form onSubmit={submit} aria-busy={busy} noValidate>
        <header className="inv-dialog-heading">
          <div>
            <h2 id="stock-dialog-title">{titles[mode][0]} <small lang="ur" dir="rtl">{titles[mode][1]}</small></h2>
            <span>{product.name}</span>
          </div>
          <button type="button" className="inv-icon-button" aria-label="Close stock dialog" disabled={busy} onClick={onClose}>
            <X size={20} />
          </button>
        </header>
        <div className="inv-dialog-body">
          {error && <p className="inv-notice inv-notice--error" role="alert"><T>{error}</T></p>}
          {mode === "history" ? (
            <>
              <p className="inv-stock-time"><T>{"Pakistan time (PKT)"}</T></p>
              {moves.length === 0 && <p role="status"><T>{busy ? "Loading movements…" : historyReady ? "No stock movements." : "History is unavailable."}</T></p>}
              <ol className="inv-movement-list">
                {moves.map(move => (
                  <li key={move.id}>
                    <time dateTime={move.created_at}>{pakistanTime.format(new Date(move.created_at))}</time>
                    <strong><T>{move.movement_type === "OPENING_STOCK" ? "Opening stock" : move.movement_type === "STOCK_ADJUSTMENT" ? "Stock adjustment" : move.movement_type}</T></strong>
                    <span>{formatQuantity(move.previous_quantity)} {move.unit} → {formatQuantity(move.resulting_quantity)} {move.unit} ({formatQuantity(move.quantity_change, true)} {move.unit})</span>
                    <span>{move.reason}</span>
                    {move.notes && <small>{move.notes}</small>}
                    {move.transaction_reference && <small><T>{"Reference "}</T>{move.transaction_reference}</small>}
                  </li>
                ))}
              </ol>
              {(cursor || error) && <button className="inv-secondary" type="button" disabled={busy} onClick={() => loadHistory(cursor)}>
                <T>{error ? "Retry" : "Load older movements"}</T>
              </button>}
            </>
          ) : mode === "adjust" ? (
            <fieldset disabled={busy}>
              <p className="inv-label-row"><T>{"Current stock "}</T><span lang="ur" dir="rtl">موجودہ اسٹاک</span> <strong>{formatQuantity(current)} {product.unit}</strong></p>
              <div className="inv-form-grid">
                <label><span className="inv-label-row"><T>{"Direction "}</T><span lang="ur" dir="rtl">سمت</span></span>
                  <select value={direction} onChange={event => setDirection(event.target.value)}>
                    <option value="increase"><T>{"Increase / اضافہ"}</T></option>
                    <option value="decrease"><T>{"Decrease / کمی"}</T></option>
                  </select>
                </label>
                <label><span className="inv-label-row"><T>{"Quantity ("}</T>{product.unit}) <span lang="ur" dir="rtl">مقدار</span></span>
                  <input name="adjustment_quantity" inputMode={packaged ? "numeric" : "decimal"} required
                    value={quantity} onChange={event => setQuantity(event.target.value)} />
                </label>
                <label><span className="inv-label-row"><T>{"Reason "}</T><span lang="ur" dir="rtl">وجہ</span></span>
                  <select name="adjustment_reason_choice" required value={reasonChoice} onChange={event => setReasonChoice(event.target.value)}>
                    <option value=""><T>{"Select a reason"}</T></option>
                    {adjustmentReasons.map(([label, urdu]) => <option key={label} value={label}><T>{label}</T> · {urdu}</option>)}
                    <option value="other"><T>{"Other · دیگر"}</T></option>
                  </select>
                </label>
                {reasonChoice === "other" && (
                  <label><span className="inv-label-row"><T>{"Describe the reason "}</T><span lang="ur" dir="rtl">وجہ لکھیں</span></span>
                    <input name="adjustment_reason" required maxLength={200} value={customReason} onChange={event => setCustomReason(event.target.value)} />
                  </label>
                )}
                <label><span className="inv-label-row"><T>{"Additional notes (optional) "}</T><span lang="ur" dir="rtl">اضافی تفصیل</span></span>
                  <textarea maxLength={1000} value={notes} onChange={event => setNotes(event.target.value)} />
                </label>
              </div>
              <div className="inv-profit">
                <strong className="inv-label-row"><T>{"Resulting stock "}</T><span lang="ur" dir="rtl">نیا اسٹاک</span></strong>
                <output><T>{valid ? `${formatQuantity(preview / 1000)} ${product.unit}` : "—"}</T></output>
              </div>
            </fieldset>
          ) : (
            <p><T>{mode === "archive"
              ? "Archive this zero-stock item from active inventory. Its barcode and history stay on record."
              : "Restore this product to active inventory."}</T></p>
          )}
        </div>
        <footer className="inv-dialog-footer">
          <button type="button" className="inv-secondary" disabled={busy} onClick={onClose}><T>{mode === "history" ? "Close" : "Cancel"}</T></button>
          {mode !== "history" && <button type="submit" className="inv-primary" disabled={busy}>
            <T>{busy ? "Saving…" : mode === "adjust" ? "Save Adjustment" : titles[mode][0]}</T>
          </button>}
        </footer>
      </form>
    </dialog>
  );
}
