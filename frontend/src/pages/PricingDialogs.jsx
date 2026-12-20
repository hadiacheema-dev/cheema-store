// text-localized
import {T} from "../ui/Language";
import { useCallback,useEffect, useRef, useState } from "react";
import { X } from "lucide-react";
import api from "../services/api";
import { formatPrice } from "./inventoryPresentation";
import { inventoryFailure, paisa } from "./inventoryValidation";

export const districts = ["Islamabad", "Rawalpindi"];
export const referenceTypes = {
  GOVERNMENT_NOTIFIED_RETAIL: "Government-notified retail",
  PBS_SURVEY_AVERAGE: "PBS survey average",
  WHOLESALE_MARKET: "Wholesale market"
};

const pakistanDate = new Intl.DateTimeFormat("en-PK", {
  dateStyle: "medium", timeStyle: "short", timeZone: "Asia/Karachi"
});
export const formatPriceDate = value => value ? pakistanDate.format(new Date(value)) : "No update recorded";

function failureMessage(error) {
  return error.response?.data?.error?.fields?.[0]?.message
    || (error.response?.status < 500 && error.response?.data?.error?.message)
    || inventoryFailure(error, "save").text;
}

export function PriceDialog({ title, children, busy, onClose }) {
  const dialog = useRef(null);
  useEffect(() => {
    const node = dialog.current;
    node.showModal();
    return () => node.close();
  }, []);
  return (
    <dialog ref={dialog} className="inv-dialog pricing-dialog" aria-labelledby="pricing-dialog-title"
      onCancel={event => { event.preventDefault(); if (!busy) onClose(); }}>
      <header className="inv-dialog-heading">
        <h2 id="pricing-dialog-title"><T>{title}</T></h2>
        <button type="button" className="inv-icon-button" disabled={busy} onClick={onClose} aria-label="Close price dialog">
          <X size={20} />
        </button>
      </header>
      {children}
    </dialog>
  );
}

export function PriceEditor({ products, onClose, onSaved }) {
  const [rows, setRows] = useState(() => products.map(product => ({
    product, purchase: product.purchase_price, sale: product.selling_price
  })));
  const [reason, setReason] = useState("");
  const [review, setReview] = useState(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const operation = useRef(null);
  const lock = useRef(false);

  const change = (id, field, value) => setRows(current => current.map(row => row.product.id === id ? { ...row, [field]: value } : row));
  const validRows = rows.every(row => {
    const sale = paisa(row.sale);
    const purchase = paisa(row.purchase);
    return sale > 0 && (row.product.product_type === "SERVICE" || (purchase > 0 && sale > purchase));
  });
  const changed = rows.filter(({ product, purchase, sale }) =>
    paisa(purchase) !== paisa(product.purchase_price) || paisa(sale) !== paisa(product.selling_price)
  );

  async function submit(event) {
    event.preventDefault();
    if (lock.current) return;
    setError("");
    if (!reason.trim() || !validRows || changed.length === 0) {
      setError("Enter a reason and at least one changed price. Selling prices must be positive and above merchandise cost.");
      return;
    }
    if (!review) {
      setReview(true);
      return;
    }
    const payload = {
      reason: reason.trim(),
      changes: changed.map(({ product, purchase, sale }) => ({
        product_id: product.id, previous_purchase_price: product.purchase_price,
        previous_selling_price: product.selling_price,
        ...(product.product_type !== "SERVICE" && { purchase_price: purchase.trim() }),
        selling_price: sale.trim()
      }))
    };
    const signature = JSON.stringify(payload);
    if (operation.current?.signature !== signature) operation.current = { signature, id: crypto.randomUUID() };
    lock.current = true;
    setBusy(true);
    try {
      await api.post("/pricing/updates", { ...payload, operation_id: operation.current.id }, { timeout: 10000 });
      onSaved("Price update recorded.");
    } catch (failure) {
      setError(failureMessage(failure));
    } finally {
      lock.current = false;
      setBusy(false);
    }
  }

  return (
    <PriceDialog title={review ? "Review Price Changes · قیمتوں کی تصدیق" : "Update Prices · قیمت تبدیل کریں"}
      busy={busy} onClose={onClose}>
      <form onSubmit={submit} aria-busy={busy}>
        <div className="inv-dialog-body">
          {error && <p className="inv-notice inv-notice--error" role="alert"><T>{error}</T></p>}
          <fieldset disabled={busy}>
            {(review ? changed : rows).map(({ product, purchase, sale }) => {
              const service = product.product_type === "SERVICE";
              return (
                <div className="pricing-edit-row" key={product.id}>
                  <strong>{product.name} · {product.unit}</strong>
                  {review ? (
                    <dl className="pricing-review">
                      {!service && <div><dt><T>{"Purchase price"}</T></dt><dd>{formatPrice(product.purchase_price)} → {formatPrice(purchase)}</dd></div>}
                      <div><dt><T>{service ? "Grinding charge" : "Selling price"}</T></dt><dd>{formatPrice(product.selling_price)} → {formatPrice(sale)}</dd></div>
                      {!service && product.gross_profit_per_unit != null && <div><dt><T>{"Gross profit per unit"}</T></dt><dd>{formatPrice(product.gross_profit_per_unit)} → {formatPrice(((paisa(sale) - paisa(purchase)) / 100).toFixed(2))}</dd></div>}
                    </dl>
                  ) : (
                    <div className="inv-form-grid">
                      {!service && <label><T>{"Purchase price (PKR) "}</T><small lang="ur" dir="rtl">قیمت خرید</small>
                        <input inputMode="decimal" value={purchase} onChange={event => change(product.id, "purchase", event.target.value)} required />
                      </label>}
                      <label><T>{service ? "Grinding charge (PKR/kg)" : "Selling price (PKR)"}</T> <small lang="ur" dir="rtl"><T>{service ? "پسائی کا معاوضہ" : "قیمت فروخت"}</T></small>
                        <input inputMode="decimal" value={sale} onChange={event => change(product.id, "sale", event.target.value)} required />
                      </label>
                    </div>
                  )}
                </div>
              );
            })}
            <div className="inv-form-grid">
              <label><T>{"Reason "}</T><small lang="ur" dir="rtl">وجہ</small>
                <input required maxLength={200} value={reason} readOnly={review} onChange={event => setReason(event.target.value)} />
              </label>
            </div>
          </fieldset>
        </div>
        <footer className="inv-dialog-footer">
          <button type="button" className="inv-secondary" disabled={busy} onClick={review ? () => setReview(false) : onClose}><T>{review ? "Back" : "Cancel"}</T></button>
          <button className="inv-primary" type="submit" disabled={busy}><T>{busy ? "Saving…" : review ? "Confirm Price Update" : "Review Changes"}</T></button>
        </footer>
      </form>
    </PriceDialog>
  );
}

export function PriceHistory({ product, onClose }) {
  const [history, setHistory] = useState([]);
  const [cursor, setCursor] = useState(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const load = useCallback(async (before, signal) => {
    setBusy(true);
    setError("");
    try {
      const { data } = await api.get(`/pricing/${product.id}/history`, { params: { before_id: before }, signal, timeout: 10000 });
      if (signal?.aborted) return;
      setHistory(current => before ? [...current, ...data.prices] : data.prices);
      setCursor(data.next_before_id);
    } catch (failure) {
      if (!signal?.aborted) setError(inventoryFailure(failure, "load").text);
    } finally {
      if (!signal?.aborted) setBusy(false);
    }
  }, [product.id]);

  useEffect(() => {
    const controller = new AbortController();
    load(null, controller.signal);
    return () => controller.abort();
  }, [product.id, load]);
  const service = product.product_type === "SERVICE";
  return (
    <PriceDialog title={`Price History · ${product.name}`} onClose={onClose}>
      <div className="inv-dialog-body">
        <p><T>{"Pakistan time (PKT) · "}</T>{product.unit}</p>
        {error && <p className="inv-notice inv-notice--error" role="alert"><T>{error}</T></p>}
        {busy && <p role="status"><T>{"Loading price history…"}</T></p>}
        {!busy && !error && !history.length && <p><T>{"No price changes recorded."}</T></p>}
        <ol className="inv-movement-list">
          {history.map(item => <li key={item.id}>
            <time dateTime={item.created_at}>{formatPriceDate(item.created_at)}</time>
            {!service && <span><T>{"Purchase "}</T>{formatPrice(item.previous_purchase_price)} → {formatPrice(item.new_purchase_price)}</span>}
            <span><T>{service ? "Charge" : "Selling"}</T> {formatPrice(item.previous_selling_price)} → {formatPrice(item.new_selling_price)}</span>
            <strong>{item.reason}</strong>
          </li>)}
        </ol>
        {(cursor || error) && <button type="button" className="inv-secondary" disabled={busy} onClick={() => load(cursor)}><T>{error ? "Retry" : "Load older changes"}</T></button>}
      </div>
    </PriceDialog>
  );
}

export function PriceReferences({ product, district, enabled, onClose, onSaved }) {
  const [entry, setEntry] = useState({
    district: district || districts[0], price_type: "GOVERNMENT_NOTIFIED_RETAIL", reference_unit: product.unit,
    amount: "", source_url: "", effective_date: "", valid_until: "", verified: false, is_maximum: false
  });
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);
  const lock = useRef(false);
  const field = event => {
    const { name, value, type, checked } = event.target;
    setEntry(current => ({ ...current, [name]: type === "checkbox" ? checked : value,
      ...((name === "verified" && !checked || name === "price_type" && value !== "GOVERNMENT_NOTIFIED_RETAIL") && { is_maximum: false })
    }));
  };
  async function save(event) {
    event.preventDefault();
    if (lock.current) return;
    lock.current = true;
    setBusy(true);
    setError("");
    try {
      await api.post("/pricing/references", { ...entry, valid_until: entry.valid_until || null, product_id: product.id }, { timeout: 10000 });
      onSaved("Reference saved.", entry.district);
    } catch (failure) {
      setError(failureMessage(failure));
    } finally {
      lock.current = false;
      setBusy(false);
    }
  }
  return (
    <PriceDialog title={`Reference Prices · ${product.name}`} busy={busy} onClose={onClose}>
      <form onSubmit={save}>
        <div className="inv-dialog-body">
          <p><T>{district ? `Reference prices for ${district}` : "Select a district on the page to review its references."}</T></p>
          {error && <p className="inv-notice inv-notice--error" role="alert"><T>{error}</T></p>}
          <ul className="inv-movement-list">
            {Object.entries(referenceTypes).map(([key, label]) => {
              const value = product.references.find(reference => reference.price_type === key);
              return <li key={key}>
                <strong><T>{label}</T></strong>
                {value ? <>
                  <span>{formatPrice(value.amount)} / {value.reference_unit} · <T>{value.status}</T></span>
                  <span><T>{"Effective "}</T>{value.effective_date}{value.valid_until && ` through ${value.valid_until}`}</span>
                  <a href={value.source_url} target="_blank" rel="noreferrer"><T>{"View source"}</T></a>
                </> : <span><T>{"Unavailable"}</T></span>}
              </li>;
            })}
          </ul>
          {enabled && <fieldset disabled={busy}>
            <h3><T>{"Add reference · حوالہ شامل کریں"}</T></h3>
            <div className="inv-form-grid">
              <label><T>{"District "}</T><select name="district" value={entry.district} onChange={field}>{districts.map(item => <option key={item} value={item}>{item}</option>)}</select></label>
              <label><T>{"Reference type "}</T><select name="price_type" value={entry.price_type} onChange={field}>{Object.entries(referenceTypes).map(([key, label]) => <option key={key} value={key}><T>{label}</T></option>)}</select></label>
              <label><T>{"Amount (PKR) "}</T><input name="amount" inputMode="decimal" value={entry.amount} onChange={field} required /></label>
              <label><T>{"Unit "}</T><select name="reference_unit" value={entry.reference_unit} onChange={field}>
                {(product.unit === "kg" ? ["kg", "gram"] : product.unit === "litre" ? ["litre", "ml"] : [product.unit]).map(unit => <option key={unit} value={unit}><T>{unit}</T></option>)}
              </select></label>
              <label><T>{"Effective date "}</T><input name="effective_date" type="date" value={entry.effective_date} onChange={field} required /></label>
              <label><T>{"Valid through "}</T><input name="valid_until" type="date" value={entry.valid_until} onChange={field} required={entry.verified} /></label>
              <label className="pricing-source"><T>{"Source URL "}</T><input name="source_url" type="url" value={entry.source_url} onChange={field} required /></label>
            </div>
            <label className="pricing-checkbox"><input type="checkbox" name="verified" checked={entry.verified} onChange={field} /><T>{" I verified the source and validity dates"}</T></label>
            {entry.price_type === "GOVERNMENT_NOTIFIED_RETAIL" && entry.verified &&
              <label className="pricing-checkbox"><input type="checkbox" name="is_maximum" checked={entry.is_maximum} onChange={field} /><T>{" The notice sets a maximum price"}</T></label>}
          </fieldset>}
        </div>
        {enabled && <footer className="inv-dialog-footer"><button className="inv-primary" disabled={busy}><T>{busy ? "Saving…" : "Save Reference"}</T></button></footer>}
      </form>
    </PriceDialog>
  );
}
