// text-localized
import {T} from "../ui/Language";
import { useEffect, useRef, useState } from "react";
import { ScanLine, X } from "lucide-react";
import BarcodeInput from "../components/BarcodeInput";
import api from "../services/api";
import { availableStock, formatPrice, productTypes, statuses, stockStatus } from "./inventoryPresentation";
import { inventoryFailure } from "./inventoryValidation";

function lookupFailure(failure, branchName) {
  switch (failure.response?.data?.error?.code) {
    case "barcode_not_found":
      return {
        text: "Product not found. Please check the barcode.",
        urdu: "چیز نہیں ملی۔ براہِ کرم بارکوڈ چیک کریں۔"
      };
    case "barcode_unavailable_at_branch":
      return {
        text: `This product is unavailable at ${branchName}.`,
        urdu: `${branchName} میں یہ چیز دستیاب نہیں ہے۔`
      };
    default:
      return inventoryFailure(failure, "load");
  }
}

export default function InventoryBarcodeLookup({ branchName, onClose }) {
  const [value, setValue] = useState("");
  const [acceptTab, setAcceptTab] = useState(false);
  const [result, setResult] = useState(null);
  const inputRef = useRef(null);
  const request = useRef(null);

  useEffect(() => {
    inputRef.current.focus();
    return () => request.current?.controller.abort();
  }, []);

  const lookup = async raw => {
    const barcode = raw.trim();
    if (!barcode) return;
    setValue("");
    inputRef.current.focus();
    if (request.current?.barcode === barcode) return;
    request.current?.controller.abort();
    const controller = new AbortController();
    request.current = { barcode, controller };
    setResult({ status: "loading", barcode });

    try {
      const { data } = await api.get("/inventory/barcode", {
        params: { barcode }, timeout: 10000, signal: controller.signal
      });
      if (!controller.signal.aborted) setResult({ status: "found", product: data });
    } catch (failure) {
      if (!controller.signal.aborted) {
        setResult({ status: "error", barcode, message: lookupFailure(failure, branchName) });
      }
    } finally {
      if (request.current?.controller === controller) request.current = null;
    }
  };

  const product = result?.product;
  return (
    <section id="inventory-barcode" className="inv-panel inv-barcode-panel" aria-labelledby="inv-barcode-title">
      <header className="inv-barcode-heading">
        <h2 id="inv-barcode-title"><T>{"\n          Scan barcode "}</T><small lang="ur" dir="rtl">بارکوڈ اسکین کریں</small>
        </h2>
        <button type="button" className="inv-icon-button" aria-label="Close barcode lookup" onClick={onClose}><X size={20} /></button>
      </header>
      <div className="inv-barcode-controls">
        <label>
          <span><T>{"Scan or type a barcode "}</T><small lang="ur" dir="rtl">بارکوڈ اسکین کریں یا لکھیں</small></span>
          <BarcodeInput ref={inputRef} value={value} onChange={event => setValue(event.target.value)}
            acceptTab={acceptTab} onScan={lookup} aria-describedby="inv-barcode-suffix" />
        </label>
        <button className="inv-primary" type="button" disabled={!value.trim()} onClick={() => lookup(value)}>
          <ScanLine size={18} aria-hidden="true" /><T>{" Find Product\n        "}</T></button>
      </div>
      <label className="inv-barcode-suffix" id="inv-barcode-suffix">
        <input type="checkbox" checked={acceptTab} onChange={event => setAcceptTab(event.target.checked)} /><T>{"\n        Accept Tab as a scanner suffix "}</T><small lang="ur" dir="rtl">اسکینر کے لیے ٹیب استعمال کریں</small>
      </label>
      {result?.status === "loading" && <p className="inv-barcode-result" role="status"><T>{"Looking up barcode…"}</T></p>}
      {result?.status === "error" && (
        <div className="inv-barcode-result inv-notice inv-notice--error">
          <p className="inv-bilingual" role="alert">
            <span>{result.message.text}</span><span lang="ur" dir="rtl">{result.message.urdu}</span>
          </p>
          {result.message.retryable && <button className="inv-secondary" type="button" onClick={() => lookup(result.barcode)}><T>{"Retry"}</T></button>}
        </div>
      )}
      {product && (
        <div className="inv-barcode-result inv-barcode-product" role="status">
          <div>
            <small><T>{"Product found "}</T><span lang="ur" dir="rtl">چیز مل گئی</span> · {product.barcode}</small>
            <strong>{product.name}</strong>
            {product.name_urdu && <span lang="ur" dir="rtl">{product.name_urdu}</span>}
            <small><T>{productTypes[product.product_type]}</T></small>
          </div>
          <div>
            <small><T>{"Selling price"}</T></small>
            <strong>{formatPrice(product.selling_price)} / {product.unit}</strong>
          </div>
          <div>
            <small><T>{"Available stock"}</T></small>
            <strong><T>{product.product_type === "SERVICE" ? "No owned stock" : availableStock(product)}</T></strong>
          </div>
          <div><span className={`inv-status inv-status--${stockStatus(product)}`}><T>{statuses[stockStatus(product)]}</T></span></div>
        </div>
      )}
    </section>
  );
}
