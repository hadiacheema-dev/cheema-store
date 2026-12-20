// text-localized
import {T,useLanguage} from "../ui/Language";
import { useEffect, useState } from "react";
import { useLocation, useOutletContext } from "react-router-dom";
import { Barcode, Boxes, MapPin, MoreHorizontal, PackageOpen, Pencil, Plus, ScanLine, Search, TriangleAlert } from "lucide-react";
import api from "../services/api";
import InventoryBarcodeLookup from "./InventoryBarcodeLookup";
import InventoryProductForm from "./InventoryProductForm";
import InventoryStockDialog from "./InventoryStockDialog";
import { availableStock, formatPrice, productTypes, sortInventory, statuses, stockStatus } from "./inventoryPresentation";
import { inventoryFailure } from "./inventoryValidation";
import "./Inventory.css";

function ProductActions({ product, archived, stockControls, onEdit, onStockAction }) {
  const archiveMode = archived ? "restore" : "archive";
  return (
    <div className="inv-stock-actions">
      {!archived && stockControls.inventory && <button className="inv-secondary inv-edit" onClick={onEdit} aria-label={`Edit ${product.name}`}>
        <Pencil size={15} aria-hidden="true" /><T>{" Edit\r\n      "}</T></button>}
      {!archived && stockControls.enabled && product.product_type !== "SERVICE" &&
        <button className="inv-secondary" onClick={() => onStockAction("adjust")}><T>{"Adjust Stock"}</T></button>}
      {(stockControls.history || stockControls.archive) && <details className="inv-row-menu" onBlur={event => {
        if (!event.currentTarget.contains(event.relatedTarget)) event.currentTarget.open = false;
      }} onKeyDown={event => {
        if (event.key === "Escape" && event.currentTarget.open) {
          event.currentTarget.open = false;
          event.currentTarget.querySelector("summary").focus();
        }
      }}>
        <summary className="inv-icon-button" aria-label={`More actions for ${product.name}`}>
          <MoreHorizontal size={19} aria-hidden="true" />
        </summary>
        <div className="inv-row-menu-items">
          {stockControls.history && <button type="button" onClick={event => {
            const menu = event.currentTarget.closest("details");
            menu.open = false;
            menu.querySelector("summary").focus();
            onStockAction("history");
          }}><T>{"History"}</T></button>}
          {stockControls.archive && <button type="button" disabled={!archived && Number(product.stock_quantity) !== 0}
            onClick={event => {
              const menu = event.currentTarget.closest("details");
              menu.open = false;
              menu.querySelector("summary").focus();
              onStockAction(archiveMode);
            }}><T>{archived ? "Restore" : "Archive"}</T></button>}
        </div>
      </details>}
    </div>
  );
}

export default function Inventory() {
  const {t}=useLanguage();
  const account = useOutletContext();
  const canArchive = account.permissions.includes("archive");
  const [products, setProducts] = useState([]);
  const [archivedProducts, setArchivedProducts] = useState([]);
  const [showArchived, setShowArchived] = useState(false);
  const [stockControls, setStockControls] = useState({});
  const [stockDialog, setStockDialog] = useState(null);
  const [branch, setBranch] = useState(null);
  const [loadState, setLoadState] = useState("loading");
  const [loadError, setLoadError] = useState(null);
  const [loadAttempt, setLoadAttempt] = useState(0);
  const [search, setSearch] = useState("");
  const [category, setCategory] = useState("");
  const [type, setType] = useState("");
  const stock = useLocation().state?.attention;
  const [stockFilter, setStockFilter] = useState(["low","out"].includes(stock) ? stock : "total");
  const [sort, setSort] = useState("name:asc");
  const [pageSize, setPageSize] = useState(25);
  const [page, setPage] = useState(1);
  const [editor, setEditor] = useState(null);
  const [scannerOpen, setScannerOpen] = useState(false);
  const [success, setSuccess] = useState("");
  const [online, setOnline] = useState(() => navigator.onLine);

  useEffect(() => {
    const updateConnection = () => setOnline(navigator.onLine);
    window.addEventListener("online", updateConnection);
    window.addEventListener("offline", updateConnection);
    return () => {
      window.removeEventListener("online", updateConnection);
      window.removeEventListener("offline", updateConnection);
    };
  }, []);

  useEffect(() => {
    const controller = new AbortController();
    const options = { signal: controller.signal, timeout: 10000 };
    Promise.all([
      api.get("/products", options),
      canArchive ? api.get("/products", { ...options, params: { archived: true } }) : { data: [] },
      api.get("/inventory/branch", options),
      api.get("/inventory/stock-controls", options)
    ])
      .then(([inventory, archived, currentBranch, controls]) => {
        if (controller.signal.aborted) return;
        setProducts(inventory.data);
        setArchivedProducts(archived.data);
        setStockControls(controls.data);
        setBranch(currentBranch.data);
        setLoadState("ready");
      })
      .catch(failure => {
        if (!controller.signal.aborted) {
          setLoadError(inventoryFailure(failure, "load"));
          setLoadState("error");
        }
      });
    return () => controller.abort();
  }, [loadAttempt, canArchive]);

  const visibleProducts = showArchived ? archivedProducts : products;
  const categories = [...new Set(visibleProducts.map(product => product.category))].sort();
  const term = search.trim().toLocaleLowerCase();
  const filtered = visibleProducts.filter(product =>
    (!category || product.category === category) &&
    (!type || product.product_type === type) &&
    (stockFilter === "total" || stockStatus(product) === stockFilter) &&
    [product.name, product.name_urdu, product.barcode].some(value =>
      value?.toLocaleLowerCase().includes(term))
  );
  const pageCount = Math.max(1, Math.ceil(filtered.length / pageSize));
  const currentPage = Math.min(page, pageCount);
  const offset = (currentPage - 1) * pageSize;
  const visiblePage = sortInventory(filtered, sort).slice(offset, offset + pageSize);
  const metrics = [
    ["Total products", "کل مصنوعات", products.length, Boxes, "total"],
    ["Low stock", "کم اسٹاک", products.filter(p => stockStatus(p) === "low").length, TriangleAlert, "low"],
    ["Out of stock", "اسٹاک ختم", products.filter(p => stockStatus(p) === "out").length, PackageOpen, "out"]
  ];

  const openEditor = (product = null) => {
    setSuccess("");
    setEditor({ product });
  };

  const onSaved = (product, editing) => {
    setProducts(current => editing
      ? current.map(item => item.id === product.id ? product : item)
      : [...current, product]);
    setEditor(null);
    setSuccess(editing ? "Product updated." : "Product added.");
  };

  const onStockChanged = (product, mode) => {
    if (mode === "archive") {
      setProducts(current => current.filter(item => item.id !== product.id));
      setArchivedProducts(current => [...current, product]);
    } else if (mode === "restore") {
      setArchivedProducts(current => current.filter(item => item.id !== product.id));
      setProducts(current => [...current, product]);
    } else {
      setProducts(current => current.map(item => item.id === product.id ? product : item));
    }
    setScannerOpen(false);
    setStockDialog(null);
    setSuccess({ adjust: "Stock adjustment recorded.", archive: "Product archived.", restore: "Product restored." }[mode]);
  };

  return (
    <section className="inventory-page" aria-labelledby="inventory-title">
      <header className="inv-heading">
        <div>
          <div className="inv-branch">
            <MapPin size={16} aria-hidden="true" />
            {branch?.name ?? (loadState === "error" ? "Branch unavailable" : "Loading branch…")}
          </div>
          <h1 id="inventory-title"><T>{"Inventory "}</T><span lang="ur" dir="rtl">اسٹاک</span></h1>
        </div>
        <div className="inv-heading-actions">
          {stockControls.inventory && <button className="inv-primary" onClick={() => openEditor()} disabled={loadState !== "ready"}>
            <Plus size={20} aria-hidden="true" />
            <span><T>{"Add Product "}</T><small lang="ur" dir="rtl">نئی چیز</small></span>
          </button>}
          <button className="inv-secondary" id="inventory-barcode-toggle" onClick={() => setScannerOpen(open => !open)}
            disabled={loadState !== "ready"} aria-expanded={scannerOpen} aria-controls="inventory-barcode">
            <ScanLine size={20} aria-hidden="true" />
            <span><T>{"Scan barcode "}</T><small lang="ur" dir="rtl">بارکوڈ</small></span>
          </button>
        </div>
      </header>

      {loadState === "ready" && (
        <div className="inv-metrics">
          {metrics.map(([label, urdu, value, Icon, color]) => (
            <button key={label} type="button" className={`inv-metric inv-metric--${color}`}
              aria-pressed={!showArchived && stockFilter === color} onClick={() => {
                setShowArchived(false);
                setStockFilter(color === stockFilter && !showArchived ? "total" : color);
                setPage(1);
              }}>
              <span className="inv-metric-icon"><Icon size={20} aria-hidden="true" /></span>
              <span>
                <span className="inv-metric-label"><T>{label}</T> <small lang="ur" dir="rtl">{urdu}</small></span>
                <strong>{value}</strong>
              </span>
            </button>
          ))}
        </div>
      )}
      {loadState === "ready" && canArchive && <div className="inv-stock-view">
        <button type="button" className="inv-secondary" aria-pressed={showArchived} onClick={() => {
          setShowArchived(value => !value);
          setCategory("");
          setType("");
          setStockFilter("total");
          setPage(1);
        }}><T>{showArchived ? "View Active Products" : "View Archived Products"}</T></button>
      </div>}

      {success && <p className="inv-notice inv-notice--success" role="status">{success}</p>}
      {!online && <p className="inv-notice inv-notice--offline inv-bilingual" role="status">
        <span><T>{"Your browser reports no network connection. Local inventory can still work."}</T></span>
        <span lang="ur" dir="rtl">براؤزر کے مطابق نیٹ ورک دستیاب نہیں۔ مقامی اسٹاک پھر بھی استعمال کیا جا سکتا ہے۔</span>
      </p>}
      {scannerOpen && <InventoryBarcodeLookup branchName={branch.name} onClose={() => {
        setScannerOpen(false);
        document.getElementById("inventory-barcode-toggle").focus();
      }} />}

      <div className="inv-panel" aria-busy={loadState === "loading"}>
        {loadState === "loading" && <p className="inv-empty" role="status"><T>{"Loading inventory…"}</T></p>}
        {loadState === "error" && loadError && (
          <div className="inv-empty">
            <p className="inv-bilingual" role="alert">
              <span>{loadError.text}</span><span lang="ur" dir="rtl">{loadError.urdu}</span>
            </p>
            <button className="inv-secondary" onClick={() => {
              setLoadState("loading");
              setLoadAttempt(attempt => attempt + 1);
            }}><T>{"Retry"}</T></button>
          </div>
        )}
        {loadState === "ready" && (
          <>
            <div className="inv-filters">
              <label>
                <span><T>{"Search inventory "}</T><small lang="ur" dir="rtl">تلاش</small></span>
                <div className="inv-search">
                  <Search size={18} aria-hidden="true" />
                  <input type="search" value={search} onChange={event => { setSearch(event.target.value); setPage(1); }}
                    placeholder={t("Product name or barcode")} />
                </div>
              </label>
              <label>
                <span><T>{"Category "}</T><small lang="ur" dir="rtl">زمرہ</small></span>
                <select value={category} onChange={event => { setCategory(event.target.value); setPage(1); }}>
                  <option value=""><T>{"All categories"}</T></option>
                  {categories.map(value => <option key={value} value={value}><T>{value}</T></option>)}
                </select>
              </label>
              <label>
                <span><T>{"Product type "}</T><small lang="ur" dir="rtl">قسم</small></span>
                <select value={type} onChange={event => { setType(event.target.value); setPage(1); }}>
                  <option value=""><T>{"All types"}</T></option>
                  {Object.entries(productTypes).map(([key, label]) => <option value={key} key={key}><T>{label}</T></option>)}
                </select>
              </label>
            </div>
            <div className="inv-list-toolbar">
              <p className="inv-result-count" aria-live="polite">
                <T>{filtered.length ? `${offset + 1}–${offset + visiblePage.length} of ${filtered.length}` : "0"}</T><T>{" products\r\n              "}</T></p>
              <label><T>{"Sort by "}</T><select value={sort} onChange={event => { setSort(event.target.value); setPage(1); }}>
                <option value="name:asc"><T>{"Name A–Z"}</T></option>
                <option value="name:desc"><T>{"Name Z–A"}</T></option>
                <option value="selling_price:asc"><T>{"Selling price ↑"}</T></option>
                <option value="selling_price:desc"><T>{"Selling price ↓"}</T></option>
                <option value="stock_quantity:asc"><T>{"Available stock ↑"}</T></option>
                <option value="stock_quantity:desc"><T>{"Available stock ↓"}</T></option>
              </select></label>
              <label><T>{"Per page "}</T><select value={pageSize} onChange={event => { setPageSize(Number(event.target.value)); setPage(1); }}>
                {[25, 50, 100].map(size => <option key={size} value={size}>{size}</option>)}
              </select></label>
            </div>
            {filtered.length ? (
              <table className="inv-table" aria-label="Branch products">
                <thead>
                  <tr>
                    <th scope="col"><T>{"Product"}</T></th>
                    <th scope="col"><T>{"Product details"}</T></th>
                    <th scope="col"><T>{"Selling price"}</T></th>
                    <th scope="col"><T>{"Available stock"}</T></th>
                    <th scope="col"><T>{"Status"}</T></th>
                    <th scope="col"><T>{"Action"}</T></th>
                  </tr>
                </thead>
                <tbody>
                  {visiblePage.map(product => {
                    const status = stockStatus(product);
                    return (
                      <tr key={product.id}>
                        <td className="inv-product-cell">
                          <strong>{product.name}</strong>
                          {product.name_urdu && <span className="inv-urdu-name" lang="ur" dir="rtl">{product.name_urdu}</span>}
                        </td>
                        <td className="inv-type-cell"><details><summary><T>{"More information"}</T></summary>
                          <p><T>{productTypes[product.product_type]}</T> / {product.category}</p>
                          {product.barcode&&<p><Barcode size={14} aria-hidden="true"/>{product.barcode}</p>}
                          {product.purchase_price!=null&&<p><T>{"Purchase price "}</T>{formatPrice(product.purchase_price)}</p>}
                        </details></td>
                        <td className="inv-price-cell">
                          <span className="inv-mobile-label"><T>{"Selling price"}</T></span>
                          <strong>{formatPrice(product.selling_price)}</strong>
                          <span className="inv-per-unit"> / {product.unit}</span>
                        </td>
                        <td className="inv-stock-cell">
                          <span className="inv-mobile-label"><T>{"Available stock"}</T></span>
                          <T>{status === "service" ? "—" : availableStock(product)}</T>
                        </td>
                        <td className="inv-status-cell">
                          <span className={`inv-status inv-status--${showArchived ? "service" : status}`}>
                            <T>{showArchived ? "Archived" : statuses[status]}</T>
                          </span>
                        </td>
                        <td className="inv-action-cell">
                          <ProductActions product={product} archived={showArchived} stockControls={stockControls}
                            onEdit={() => openEditor(product)} onStockAction={mode => setStockDialog({ mode, product })} />
                        </td>
                      </tr>
                    );
                  })}
                </tbody>
              </table>
            ) : (
              <div className="inv-empty">
                <p><T>{visibleProducts.length ? "No products match your filters." : showArchived ? "This branch has no archived products." : "This branch has no products yet."}</T></p>
                {visibleProducts.length > 0 && <button className="inv-secondary" onClick={() => {
                  setSearch("");
                  setCategory("");
                  setType("");
                  setStockFilter("total");
                  setPage(1);
                }}><T>{"Clear filters"}</T></button>}
              </div>
            )}
            {pageCount > 1 && <nav className="inv-pagination" aria-label="Inventory pages">
              <button type="button" className="inv-secondary" disabled={currentPage === 1}
                onClick={() => setPage(currentPage - 1)}><T>{"Previous"}</T></button>
              <span><T>{"Page "}</T>{currentPage}<T>{" of "}</T>{pageCount}</span>
              <button type="button" className="inv-secondary" disabled={currentPage === pageCount}
                onClick={() => setPage(currentPage + 1)}><T>{"Next"}</T></button>
            </nav>}
          </>
        )}
      </div>
      {editor && <InventoryProductForm product={editor.product} categories={categories}
        onSaved={onSaved} onClose={() => setEditor(null)} />}
      {stockDialog && <InventoryStockDialog {...stockDialog} onClose={() => setStockDialog(null)} onChanged={onStockChanged} />}
    </section>
  );
}
