// text-localized
import {T} from "../ui/Language";
import { useEffect, useState } from "react";
import { MapPin, ScanLine } from "lucide-react";
import { useOutletContext } from "react-router-dom";
import BarcodeInput from "../components/BarcodeInput";
import api from "../services/api";
import { formatPrice, sortInventory } from "./inventoryPresentation";
import { inventoryFailure } from "./inventoryValidation";
import { districts, formatPriceDate, PriceEditor, PriceHistory, PriceReferences } from "./PricingDialogs";
import "./Inventory.css";
import "./PriceManagement.css";

export default function PriceManagement() {
  const employee = useOutletContext();
  const [data, setData] = useState(null);
  const [district, setDistrict] = useState("");
  const [revision, setRevision] = useState(0);
  const [error, setError] = useState("");
  const [notice, setNotice] = useState("");
  const [search, setSearch] = useState("");
  const [category, setCategory] = useState("");
  const [sort, setSort] = useState("name:asc");
  const [pageSize, setPageSize] = useState(25);
  const [page, setPage] = useState(1);
  const [barcode, setBarcode] = useState("");
  const [exact, setExact] = useState(null);
  const [lookupError, setLookupError] = useState("");
  const [selected, setSelected] = useState([]);
  const [dialog, setDialog] = useState(null);

  useEffect(() => {
    const controller = new AbortController();
    api.get("/pricing", { params: { district: district || undefined }, signal: controller.signal, timeout: 10000 })
      .then(response => { if (!controller.signal.aborted) setData(response.data); })
      .catch(failure => { if (!controller.signal.aborted) setError(inventoryFailure(failure, "load").text); });
    return () => controller.abort();
  }, [district, revision]);

  const products = data?.products ?? [];
  const categories = [...new Set(products.map(product => product.category))].sort();
  const term = search.trim().toLocaleLowerCase();
  const matching = sortInventory(products.filter(product =>
    (exact === null || product.id === exact) && (!category || product.category === category) &&
    (!term || [product.name, product.name_urdu, product.barcode].some(text => text?.toLocaleLowerCase().includes(term)))
  ), sort);
  const pages = Math.max(1, Math.ceil(matching.length / pageSize));
  const currentPage = Math.min(page, pages);
  const offset = (currentPage - 1) * pageSize;
  const displayed = matching.slice(offset, offset + pageSize);

  async function lookup(value) {
    if (!value.trim()) return;
    setLookupError("");
    try {
      const { data: product } = await api.get("/inventory/barcode", { params: { barcode: value.trim() }, timeout: 10000 });
      setExact(product.id);
      setSearch("");
      setCategory("");
      setPage(1);
    } catch (failure) {
      setExact(null);
      const code = failure.response?.data?.error?.code;
      setLookupError(code === "barcode_not_found" ? "Product not found. Please check the barcode. · بارکوڈ چیک کریں۔"
        : code === "barcode_unavailable_at_branch" ? "This product is unavailable at this branch."
          : inventoryFailure(failure, "load").text);
    }
  }

  function saved(message, newDistrict) {
    setDialog(null);
    setNotice(message);
    setData(null);
    setError("");
    setSelected([]);
    if (newDistrict) setDistrict(newDistrict);
    setRevision(value => value + 1);
  }

  function toggleSelection(id) {
    setSelected(previous => previous.includes(id) ? previous.filter(item => item !== id)
      : previous.length < 100 ? [...previous, id] : previous);
  }

  return (
    <section className="inventory-page pricing-page" aria-labelledby="pricing-title">
      <header className="inv-heading">
        <div>
          <div className="inv-branch"><MapPin size={16} aria-hidden="true" />{data?.branch_name ?? "Active branch"}</div>
          <h1 id="pricing-title"><T>{"Price Management "}</T><span lang="ur" dir="rtl">قیمتوں کا انتظام</span></h1>
        </div>
        {data?.writes_enabled && <button className="inv-primary" disabled={!selected.length} onClick={() =>
          setDialog({ type: "edit", products: products.filter(product => selected.includes(product.id)) })
        }><T>{"Update Selected Prices ("}</T>{selected.length})</button>}
      </header>
      <p className="pricing-description"><T>{"Gross profit is selling price minus purchase price. Net profit also accounts for expenses."}</T></p>
      {data && !data.writes_enabled && <p className="inv-notice inv-notice--offline"><T>{"Price updates are disabled on this server."}</T></p>}
      {notice && <p className="inv-notice inv-notice--success" role="status"><T>{notice}</T></p>}
      {error && <div className="inv-notice inv-notice--error" role="alert">
        <T>{error}</T> <button className="inv-secondary" onClick={() => { setError(""); setRevision(value => value + 1); }}><T>{"Retry"}</T></button>
      </div>}
      {!data && !error && <p role="status"><T>{"Loading prices…"}</T></p>}
      {data && (
        <div className="inv-panel pricing-panel">
          <div className="inv-filters">
            <label><T>{"Search "}</T><small lang="ur" dir="rtl">تلاش</small>
              <input type="search" placeholder="Name or barcode" value={search} onChange={event => { setSearch(event.target.value); setExact(null); setPage(1); }} />
            </label>
            <label><T>{"Category "}</T><small lang="ur" dir="rtl">زمرہ</small>
              <select value={category} onChange={event => { setCategory(event.target.value); setPage(1); }}>
                <option value=""><T>{"All categories"}</T></option>
                {categories.map(item => <option key={item} value={item}>{item}</option>)}
              </select>
            </label>
            <label><T>{"Reference district "}</T><small lang="ur" dir="rtl">ضلع</small>
              <select value={district} onChange={event => { setData(null); setError(""); setDistrict(event.target.value); }}>
                <option value=""><T>{"Choose a district"}</T></option>
                {districts.map(item => <option key={item} value={item}>{item}</option>)}
              </select>
            </label>
          </div>
          <div className="pricing-barcode">
            <label><T>{"Exact barcode lookup "}</T><BarcodeInput value={barcode} onChange={event => setBarcode(event.target.value)} onScan={lookup} /></label>
            <button type="button" className="inv-secondary" disabled={!barcode.trim()} onClick={() => lookup(barcode)}>
              <ScanLine size={16} aria-hidden="true" /><T>{" Find\r\n            "}</T></button>
            {exact !== null && <button type="button" className="inv-secondary" onClick={() => { setExact(null); setBarcode(""); setPage(1); }}><T>{"Clear lookup"}</T></button>}
          </div>
          {lookupError && <p className="inv-notice inv-notice--error" role="alert">{lookupError}</p>}
          <div className="inv-list-toolbar">
            <p className="inv-result-count" aria-live="polite">{matching.length ? `${offset + 1}–${offset + displayed.length} of ${matching.length}` : 0}<T>{" products"}</T></p>
            {selected.length > 0 && <button className="inv-secondary" onClick={() => setSelected([])}><T>{"Clear selection"}</T></button>}
            <label><T>{"Sort by "}</T><select value={sort} onChange={event => { setSort(event.target.value); setPage(1); }}>
              <option value="name:asc"><T>{"Name A–Z"}</T></option><option value="name:desc"><T>{"Name Z–A"}</T></option>
              <option value="selling_price:asc"><T>{"Selling price ↑"}</T></option><option value="selling_price:desc"><T>{"Selling price ↓"}</T></option>
              <option value="purchase_price:asc"><T>{"Purchase price ↑"}</T></option><option value="purchase_price:desc"><T>{"Purchase price ↓"}</T></option>
            </select></label>
            <label><T>{"Per page "}</T><select value={pageSize} onChange={event => { setPageSize(Number(event.target.value)); setPage(1); }}>
              {[25, 50, 100].map(size => <option key={size} value={size}>{size}</option>)}
            </select></label>
          </div>
          {displayed.length ? (
            <table className="pricing-table" aria-label="Branch price list">
              <thead><tr><th><T>{"Product"}</T></th><th><T>{"Purchase"}</T></th><th><T>{"Selling"}</T></th><th><T>{"Gross profit / margin"}</T></th><th><T>{"Last update (PKT)"}</T></th><th><T>{"Government reference"}</T></th><th><T>{"Actions"}</T></th></tr></thead>
              <tbody>
                {displayed.map(product => {
                  const service = product.product_type === "SERVICE";
                  const reference = product.references.find(item => item.price_type === "GOVERNMENT_NOTIFIED_RETAIL");
                  return (
                    <tr key={product.id}>
                      <td data-label="Product">
                        <div className="pricing-product">
                          {data.writes_enabled && <input type="checkbox" aria-label={`Select ${product.name}`} checked={selected.includes(product.id)} onChange={() => toggleSelection(product.id)} />}
                          <div><strong>{product.name}</strong>
                            {product.name_urdu && <span className="inv-urdu-name" lang="ur" dir="rtl">{product.name_urdu}</span>}
                            <small>{product.category}{service && " · Grinding service"}</small>
                          </div>
                        </div>
                      </td>
                      <td data-label="Purchase"><T>{service ? "—" : `${formatPrice(product.purchase_price)} / ${product.unit}`}</T></td>
                      <td data-label={service ? "Grinding charge" : "Selling"}>{formatPrice(product.selling_price)} / {product.unit}</td>
                      <td data-label="Gross profit / margin"><T>{service || product.gross_margin_percent == null ? "—" : <>{formatPrice(product.gross_profit_per_unit)} / {product.unit}<small>{product.gross_margin_percent}<T>{"% margin"}</T></small></>}</T></td>
                      <td data-label="Last update (PKT)">{formatPriceDate(product.last_price_update)}</td>
                      <td data-label="Government reference">
                        <T>{reference ? <>{formatPrice(reference.amount)} / {reference.reference_unit}<small><T>{reference.status}</T></small></> : "Unavailable"}</T>
                        {reference?.maximum_exceeded && <strong className="pricing-warning"><T>{"Above verified maximum"}</T></strong>}
                      </td>
                      <td data-label="Actions"><div className="pricing-actions">
                        <button className="inv-secondary" disabled={!data.writes_enabled} onClick={() => setDialog({ type: "edit", products: [product] })}><T>{"Update Price"}</T></button>
                        <button className="inv-secondary" onClick={() => setDialog({ type: "history", product })}><T>{"Price History"}</T></button>
                        <button className="inv-secondary" onClick={() => setDialog({ type: "reference", product })}><T>{"Reference Prices"}</T></button>
                      </div></td>
                    </tr>
                  );
                })}
              </tbody>
            </table>
          ) : <p className="inv-empty"><T>{"No matching products."}</T></p>}
          {pages > 1 && <nav className="inv-pagination" aria-label="Price pages">
            <button className="inv-secondary" disabled={currentPage === 1} onClick={() => setPage(currentPage - 1)}><T>{"Previous"}</T></button>
            <span><T>{"Page "}</T>{currentPage}<T>{" of "}</T>{pages}</span>
            <button className="inv-secondary" disabled={currentPage === pages} onClick={() => setPage(currentPage + 1)}><T>{"Next"}</T></button>
          </nav>}
        </div>
      )}
      {dialog?.type === "edit" && <PriceEditor products={dialog.products} onClose={() => setDialog(null)} onSaved={saved} />}
      {dialog?.type === "history" && <PriceHistory product={dialog.product} onClose={() => setDialog(null)} />}
      {dialog?.type === "reference" && <PriceReferences product={dialog.product} district={district}
        enabled={employee.permissions.includes("financial")} onClose={() => setDialog(null)} onSaved={saved} />}
    </section>
  );
}
