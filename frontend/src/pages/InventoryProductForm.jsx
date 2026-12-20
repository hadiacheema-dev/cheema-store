// text-localized
import {T} from "../ui/Language";
import { cloneElement, useEffect, useId, useRef, useState } from "react";
import { ChevronDown, Save, X } from "lucide-react";
import BarcodeInput from "../components/BarcodeInput";
import api from "../services/api";
import { formatPrice, productTypes } from "./inventoryPresentation";
import { fieldFeedback, inventorySaveFailure, paisa, validateInventory } from "./inventoryValidation";

const standardCategories = ["Grocery", "Chakki", "Beverages", "Household", "Personal Care", "Dairy", "Snacks", "Other"];

function initialForm(product) {
  return {
    product_type: product?.product_type ?? "WEIGHT_OR_VOLUME",
    name: product?.name ?? "",
    name_urdu: product?.name_urdu ?? "",
    barcode: product?.barcode ?? "",
    category: product?.category ?? "Grocery",
    unit: product?.unit ?? "kg",
    pack_size: product?.pack_size ?? "",
    pack_unit: product?.pack_unit ?? "",
    stock_quantity: product?.stock_quantity ?? "",
    minimum_stock: product?.minimum_stock ?? "5",
    purchase_price: product?.purchase_price ?? "",
    selling_price: product?.selling_price ?? ""
  };
}

function Field({ label, urdu, form, errors, children, action }) {
  const id = useId();
  const field = children.props.name;
  const code = errors[field];
  const message = code && fieldFeedback(field, code, form);
  return (
    <div className="inv-field">
      <label>
        <span><T>{label}</T> <small lang="ur" dir="rtl">{urdu}</small></span>
        {cloneElement(children, {
          "aria-invalid": code ? true : undefined,
          "aria-describedby": code ? id : undefined
        })}
      </label>
      {message && <p className="inv-field-error inv-bilingual" id={id}>
        <span>{message[0]}</span>
        <span lang="ur" dir="rtl">{message[1]}</span>
      </p>}
      {action}
    </div>
  );
}

export default function InventoryProductForm({ product, categories, onSaved, onClose }) {
  const [form, setForm] = useState(() => initialForm(product));
  const [feedback, setFeedback] = useState({ fields: {}, notice: null });
  const [saving, setSaving] = useState(false);
  const [barcodeEditable, setBarcodeEditable] = useState(() => !product?.barcode);
  const saveLock = useRef(false);
  const focusRequested = useRef(false);
  const formRef = useRef(null);
  const dialogRef = useRef(null);
  const barcodeRef = useRef(null);
  const service = form.product_type === "SERVICE";
  const packaged = form.product_type === "PACKAGED";
  const units = packaged ? ["packet", "bottle", "piece"] : ["kg", "litre"];
  const cost = paisa(form.purchase_price);
  const charge = paisa(form.selling_price);
  const validMargin = !service && cost > 0 && charge > cost;
  const savedPrices = product && form.purchase_price === product.purchase_price
    && form.selling_price === product.selling_price;
  const gross = savedPrices ? product.gross_profit_per_unit : ((charge - cost) / 100).toFixed(2);
  const availableCategories = [...new Set([...standardCategories, ...categories, form.category])];
  const fieldProps = { form, errors: feedback.fields };

  useEffect(() => {
    const dialog = dialogRef.current;
    dialog.showModal();
    return () => dialog.close();
  }, []);

  useEffect(() => {
    if (product?.barcode && barcodeEditable) {
      barcodeRef.current.focus();
      barcodeRef.current.select();
    }
  }, [barcodeEditable, product]);

  useEffect(() => {
    if (saving || !focusRequested.current) return;
    focusRequested.current = false;
    const first = formRef.current.querySelector("[aria-invalid='true']:not(:disabled)");
    if (first) {
      const details = first.closest("details");
      if (details) details.open = true;
      first.focus();
    } else {
      formRef.current.querySelector("[role='alert']")?.focus();
    }
  }, [feedback, saving]);

  const setField = ({ target: { name, value } }) => {
    if (name === "product_type") {
      const serviceType = value === "SERVICE";
      setForm({
        ...form,
        product_type: value,
        category: serviceType ? "Chakki" : form.product_type === "SERVICE" ? "Grocery" : form.category,
        unit: value === "PACKAGED" ? "packet" : "kg",
        pack_size: "",
        pack_unit: "",
        purchase_price: "",
        selling_price: "",
        stock_quantity: "",
        minimum_stock: serviceType ? "0" : "5"
      });
      setFeedback(current => ({ ...current, fields: {} }));
      return;
    }
    const next = { ...form, [name]: value };
    setForm(next);
    setFeedback(current => {
      const affected = [name];
      if (name === "purchase_price") affected.push("selling_price");
      if (name === "pack_size") affected.push("pack_unit");
      if (name === "pack_unit") affected.push("pack_size");
      if (!affected.some(field => current.fields[field])) return current;
      const errors = validateInventory(next);
      const fields = { ...current.fields };
      for (const field of affected) {
        if (!fields[field]) continue;
        if (errors[field]) fields[field] = errors[field];
        else delete fields[field];
      }
      return { ...current, fields };
    });
  };

  const showFailure = result => {
    focusRequested.current = true;
    setFeedback(result);
  };

  const submit = async (event) => {
    event.preventDefault();
    if (saveLock.current) return;
    const fields = validateInventory(form);
    if (product) {
      delete fields.purchase_price;
      delete fields.selling_price;
    }
    if (Object.keys(fields).length) {
      const uneditable = Object.keys(fields).some(field =>
        !formRef.current.querySelector(`[name="${field}"]:not([disabled])`));
      showFailure({ fields, notice: uneditable ? {
        text: "This product has an invalid unit or type. Close the form and reload inventory.",
        urdu: "اس چیز کی اکائی یا قسم درست نہیں۔ فارم بند کر کے اسٹاک دوبارہ کھولیں۔"
      } : null });
      return;
    }

    saveLock.current = true;
    setSaving(true);
    setFeedback({ fields: {}, notice: null });
    const data = {
      name: form.name,
      name_urdu: form.name_urdu,
      barcode: form.barcode,
      unit: form.unit,
      category: form.category,
      product_type: form.product_type,
      ...(!product && { selling_price: form.selling_price }),
      ...(!service && {
        ...(!product && { purchase_price: form.purchase_price }),
        ...(!product && { stock_quantity: form.stock_quantity }),
        minimum_stock: form.minimum_stock
      }),
      ...(packaged && { pack_size: form.pack_size || null, pack_unit: form.pack_unit || null })
    };

    try {
      const options = { timeout: 10000 };
      const response = product ? await api.put(`/products/${product.id}`, data, options) : await api.post("/products", data, options);
      onSaved(response.data, Boolean(product));
    } catch (failure) {
      const visibleFields = new Set([...formRef.current.querySelectorAll("[name]:not([disabled])")]
        .map(control => control.name));
      showFailure(inventorySaveFailure(failure, visibleFields));
    } finally {
      saveLock.current = false;
      setSaving(false);
    }
  };

  return (
    <dialog ref={dialogRef} className="inv-dialog" aria-labelledby="inv-dialog-title"
      onCancel={event => { event.preventDefault(); if (!saveLock.current) onClose(); }}>
      <form ref={formRef} onSubmit={submit} noValidate aria-busy={saving}>
        <header className="inv-dialog-heading">
          <div>
            <h2 id="inv-dialog-title"><T>{product ? "Edit Product" : "Add Product"}</T></h2>
            <span lang="ur" dir="rtl"><T>{product ? "تفصیل تبدیل کریں" : "نئی چیز شامل کریں"}</T></span>
          </div>
          <button type="button" className="inv-icon-button" aria-label="Close editor" onClick={onClose} disabled={saving}>
            <X size={22} />
          </button>
        </header>
        <div className="inv-dialog-body">
          {feedback.notice && <p className="inv-notice inv-notice--error inv-bilingual" role="alert" tabIndex={-1}>
            <span>{feedback.notice.text}</span><span lang="ur" dir="rtl">{feedback.notice.urdu}</span>
          </p>}
          {product && <p className="inv-notice"><T>{"Use Price Management to change prices or service charges."}</T></p>}
          <fieldset disabled={saving}>
            <div className="inv-form-grid">
              <Field {...fieldProps} label="Product type" urdu="قسم">
                <select name="product_type" value={form.product_type} onChange={setField} disabled={Boolean(product)}>
                  {Object.entries(productTypes).map(([key, label]) => <option value={key} key={key}><T>{label}</T></option>)}
                </select>
              </Field>
              <Field {...fieldProps} label={service ? "Service name" : "Product name"} urdu={service ? "خدمت کا نام" : "چیز کا نام"}>
                <input name="name" value={form.name} onChange={setField} required autoFocus />
              </Field>
              <Field {...fieldProps} label="Barcode (optional)" urdu="بارکوڈ"
                action={!barcodeEditable && <button type="button" className="inv-secondary inv-change-barcode"
                  onClick={() => setBarcodeEditable(true)}><T>{"Change barcode"}</T></button>}>
                <BarcodeInput ref={barcodeRef} name="barcode" value={form.barcode}
                  onChange={setField} readOnly={!barcodeEditable} />
              </Field>
              {!service && (
                <>
                  <Field {...fieldProps} label={packaged ? "Selling unit" : "Base unit"} urdu="اکائی">
                    <select name="unit" value={form.unit} onChange={setField} disabled={Boolean(product)}>
                      {units.map(unit => <option key={unit} value={unit}><T>{unit}</T></option>)}
                    </select>
                  </Field>
                  {!product && (
                    <Field {...fieldProps} label={`Opening stock (${form.unit})`} urdu="ابتدائی اسٹاک">
                      <input name="stock_quantity" inputMode={packaged ? "numeric" : "decimal"}
                        value={form.stock_quantity} onChange={setField} required />
                    </Field>
                  )}
                  {(!product || product.purchase_price != null) && <Field {...fieldProps} label={`Purchase price (PKR / ${form.unit})`} urdu="قیمت خرید">
                    <input name="purchase_price" inputMode="decimal" readOnly={Boolean(product)}
                      value={form.purchase_price} onChange={setField} required />
                  </Field>}
                </>
              )}
              <Field {...fieldProps} label={service ? "Grinding charge (PKR / kg)" : `Selling price (PKR / ${form.unit})`}
                urdu={service ? "پسائی کا معاوضہ" : "قیمت فروخت"}>
                <input name="selling_price" inputMode="decimal" readOnly={Boolean(product)}
                  value={form.selling_price} onChange={setField} required />
              </Field>
              {packaged && (
                <>
                  <Field {...fieldProps} label="Pack size (optional)" urdu="پیک کا وزن یا حجم">
                    <input name="pack_size" inputMode="decimal"
                      value={form.pack_size} onChange={setField} required={Boolean(form.pack_unit)} />
                  </Field>
                  <Field {...fieldProps} label="Pack size unit" urdu="پیک کی اکائی">
                    <select name="pack_unit" value={form.pack_unit} onChange={setField} required={Boolean(form.pack_size)}>
                      <option value=""><T>{"Select unit"}</T></option>
                      {["kg", "gram", "litre", "ml"].map(unit => <option key={unit} value={unit}><T>{unit}</T></option>)}
                    </select>
                  </Field>
                </>
              )}
            </div>
            {!service && (!product || product.gross_profit_per_unit != null) && (
              <div className="inv-profit">
                <div>
                  <strong><T>{"Gross profit per "}</T>{form.unit}</strong>
                  <small><T>{"Selling price minus purchase price. Net profit also accounts for operating expenses."}</T></small>
                </div>
                <output><T>{validMargin ? formatPrice(gross) : "—"}</T></output>
              </div>
            )}
            <details className="inv-advanced">
              <summary><ChevronDown size={17} aria-hidden="true" /><T>{" Advanced Options "}</T><small lang="ur" dir="rtl">مزید اختیارات</small></summary>
              <div className="inv-form-grid">
                <Field {...fieldProps} label="Category" urdu="زمرہ">
                  <select name="category" value={form.category} onChange={setField}>
                    {availableCategories.map(category => <option key={category} value={category}>{category}</option>)}
                  </select>
                </Field>
                {!service && (
                  <Field {...fieldProps} label={`Minimum stock (${form.unit})`} urdu="کم از کم اسٹاک">
                    <input name="minimum_stock" inputMode={packaged ? "numeric" : "decimal"}
                      value={form.minimum_stock} onChange={setField} required />
                  </Field>
                )}
                <Field {...fieldProps} label="Urdu name (optional)" urdu="اردو نام">
                  <input name="name_urdu" lang="ur" dir="rtl" maxLength="150" value={form.name_urdu} onChange={setField} />
                </Field>
              </div>
            </details>
          </fieldset>
        </div>
        <footer className="inv-dialog-footer">
          <button type="button" className="inv-secondary" onClick={onClose} disabled={saving}><T>{"Cancel"}</T></button>
          <button type="submit" className="inv-primary" disabled={saving}>
            <Save size={17} aria-hidden="true" />
            <T>{saving ? "Saving…" : feedback.notice?.retryable ? "Try Again" : product ? "Save Changes" : "Save Product"}</T>
          </button>
        </footer>
      </form>
    </dialog>
  );
}
