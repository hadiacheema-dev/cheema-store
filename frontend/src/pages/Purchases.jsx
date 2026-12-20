// text-localized
import {T} from "../ui/Language";
import { useEffectEvent, useEffect, useRef, useState } from "react";
import { useOutletContext } from "react-router-dom";
import api from "../services/api";
import BarcodeInput from "../components/BarcodeInput";
import { business } from "../business";
import { formatPrice, formatQuantity } from "./inventoryPresentation";
import { paisa } from "./inventoryValidation";
import { methods } from "./PaymentFields";
import "./PointOfSale.css";
import "./Purchases.css";

const grants = ["suppliers", "purchase_entry", "goods_receipt", "supplier_payments", "purchase_returns"];
const permitted = employee => grants.some(grant => employee.permissions.includes(grant));
const datePK = () => new Intl.DateTimeFormat("en-CA", { timeZone: "Asia/Karachi" }).format(new Date());
const currentBranch = () => Number(api.defaults.headers.common["X-Branch-Id"]);
const emptySupplier = () => ({name:"", contact:"", phone:"", address:"", notes:"", active:true, branch_ids:[currentBranch()]});
const newDraft = () => ({supplier_id:"", purchase_date:datePK(), invoice:"", discount:"0", freight:"0", notes:"", lines:[]});
const newPayment = () => ({method:"CASH", account_id:"", amount:"", reference:""});
const input = (label, value, change, props = {}) => <label key={label}><T>{label}</T><input {...props} value={value} onChange={event => change(event.target.value)} /></label>;

function useTask() {
  const [error,setError] = useState("");
  const [busy,setBusy] = useState(false);
  const lock = useRef(false);
  const pending = useRef(null);
  function post(url, body) {
    const signature = JSON.stringify([url,body]);
    if (signature !== pending.current?.signature) pending.current = {signature,id:crypto.randomUUID()};
    return api.post(url,{...body,operation_id:pending.current.id},{timeout:10000});
  }
  async function run(action) {
    if (lock.current) return;
    lock.current = true; setBusy(true); setError("");
    try { await action(); pending.current = null; }
    catch (failure) { setError(failure.response?.data?.error?.message || "Unable to complete this request. Check the local backend and try again."); }
    finally { lock.current = false; setBusy(false); }
  }
  return {error,busy,run,post};
}

function ErrorMessage({task}) {
  return task.error && <p className="error" role="alert">{task.error} <span lang="ur" dir="rtl">دوبارہ کوشش کریں۔</span></p>;
}

export function Suppliers() {
  const employee = useOutletContext();
  const allowed = permitted(employee);
  const owner = employee.permissions.includes("suppliers");
  const task = useTask();
  const [rows,setRows] = useState([]);
  const [selected,setSelected] = useState(null);
  const [form,setForm] = useState(null);
  const [ledger,setLedger] = useState({kind:"OPENING",amount:"",reason:""});
  async function load() { setRows((await api.get("/suppliers")).data); }
  async function detail(id) { setSelected((await api.get("/suppliers/"+id)).data); }
  const initialize=useEffectEvent(()=>task.run(load));
  useEffect(() => { if (allowed) initialize(); },[allowed]);
  if (!allowed) return <section className="panel"><h1><T>{"Suppliers"}</T></h1><p><T>{"Supplier access requires an explicit grant."}</T></p></section>;
  return <div className="purchase-page">
    <section className="panel">
      <h1><T>{"Suppliers "}</T><small lang="ur" dir="rtl">سپلائرز</small></h1>
      <ErrorMessage task={task} />
      {owner && <button className="primary-btn" onClick={() => setForm(emptySupplier())}><T>{"Add Supplier"}</T></button>}
      <ul>{rows.map(row => <li key={row.id}><button className="secondary-btn" onClick={() => task.run(() => detail(row.id))}>
        {row.name} · <T>{row.active ? "Active" : "Inactive"}</T></button></li>)}</ul>
      {form && <form onSubmit={event => {
        event.preventDefault();
        task.run(async () => {
          const {id,name,contact,phone,address,notes,active,branch_ids} = form;
          const body = {name,contact,phone,address,notes,active,branch_ids};
          const {data} = id ? await api.put("/suppliers/"+id,body) : await api.post("/suppliers",body);
          setForm(null); await load(); await detail(data.id);
        });
      }}>
        <fieldset disabled={task.busy} className="purchase-fields">
          {Object.entries({name:"Business name",contact:"Contact person",phone:"Phone",address:"Address",notes:"Notes"}).map(([key,label]) =>
            input(label,form[key],value => setForm({...form,[key]:value}),{required:key==="name"}))}
          <label><input type="checkbox" checked={form.active} onChange={event => setForm({...form,active:event.target.checked})} /><T>{"Active"}</T></label>
          {employee.branches.map(branch => <label key={branch.id}><input type="checkbox" checked={form.branch_ids.includes(branch.id)}
            disabled={branch.id===currentBranch()} onChange={event => setForm({...form,branch_ids:event.target.checked ?
              [...form.branch_ids,branch.id] : form.branch_ids.filter(id => id!==branch.id)})} />{branch.name}</label>)}
          <button className="primary-btn"><T>{"Save Supplier"}</T></button>
          <button type="button" className="secondary-btn" onClick={() => setForm(null)}><T>{"Cancel"}</T></button>
        </fieldset>
      </form>}
    </section>
    {selected && <section className="panel">
      <h2>{selected.name}<T>{" · Supplier ledger"}</T></h2>
      <p>{selected.contact} {selected.phone} {selected.address}</p><p>{selected.notes}</p>
      <p><T>{"Purchases "}</T>{formatPrice(selected.total)}<T>{" · Confirmed payments "}</T>{formatPrice(selected.paid)}<T>{" · Purchase credits "}</T>{formatPrice(selected.credits)}</p>
      <p><T>{"Net payable "}</T>{formatPrice(selected.outstanding)}<T>{" · Net refund due "}</T>{formatPrice(selected.refund_due)}</p>
      {owner && <button className="secondary-btn" onClick={() => setForm({...selected,active:Boolean(selected.active)})}><T>{"Edit Supplier"}</T></button>}
      <ul>{selected.purchases.map(row => <li key={row.id}><T>{"PUR-"}</T>{row.id} · {row.purchase_date} · {formatPrice(row.total)}<T>{" · Paid "}</T>{formatPrice(row.paid)}<T>{" · Credit "}</T>{formatPrice(row.credit)}<T>{" · Due "}</T>{formatPrice(row.outstanding)}</li>)}
        {selected.adjustments.map(row => <li key={row.id}>{row.kind} · {formatPrice(row.amount)} · {row.reason} · {row.created_at}<T>{" UTC"}</T></li>)}</ul>
      <ul>{selected.entries.map((entry,index) => <li key={index}><T>{"PUR-"}</T>{entry.purchase_id} ? {entry.kind} ? {entry.description} ? {formatPrice(entry.amount)} ? <T>{entry.status}</T> ? {entry.employee}</li>)}</ul>
      {owner && <form onSubmit={event => {
        event.preventDefault(); task.run(async () => {
          await task.post("/suppliers/"+selected.id+"/adjustments",ledger);
          setLedger({kind:"CORRECTION",amount:"",reason:""}); await detail(selected.id);
        });
      }}>
        <fieldset disabled={task.busy} className="purchase-fields">
          <label><T>{"Ledger entry"}</T><select value={ledger.kind} onChange={e => setLedger({...ledger,kind:e.target.value})}><option value="OPENING"><T>{"Opening payable"}</T></option><option value="CORRECTION"><T>{"Authorized correction"}</T></option></select></label>
          {input("Amount (PKR)",ledger.amount,value => setLedger({...ledger,amount:value}),{required:true,inputMode:"decimal"})}
          {input("Reason",ledger.reason,value => setLedger({...ledger,reason:value}),{required:true})}
          <button className="secondary-btn"><T>{"Record Ledger Entry"}</T></button>
        </fieldset>
      </form>}
    </section>}
  </div>;
}

function PaymentFields({accounts, payment, setPayment}) {
  return <div className="purchase-fields">
    <label><T>{"Method"}</T><select value={payment.method} onChange={event => setPayment({...payment,method:event.target.value,account_id:"",reference:""})}>
      {Object.entries(methods).map(([key,label]) => <option key={key} value={key}><T>{label}</T></option>)}
    </select></label>
    <label><T>{"Funds account"}</T><select required value={payment.account_id} onChange={event => setPayment({...payment,account_id:event.target.value})}>
      <option value=""><T>{"Choose account"}</T></option>{accounts.filter(row => row.method===payment.method).map(row => <option key={row.id} value={row.id}>{row.name}</option>)}
    </select></label>
    {input("Amount paid (PKR)",payment.amount,amount => setPayment({...payment,amount}),{required:true,inputMode:"decimal"})}
    {payment.method!=="CASH" && input("Transfer reference",payment.reference,reference => setPayment({...payment,reference}),{required:true})}
  </div>;
}

const units = {kg:["kg","gram"],litre:["litre","ml"]};
const quantity = value => formatQuantity(value / 1000);
const billing = payment => ({...payment,account_id:Number(payment.account_id)});

export function Purchases() {
  const employee = useOutletContext();
  const allowed = permitted(employee);
  const can = permission => employee.permissions.includes(permission);
  const task = useTask();
  const [suppliers,setSuppliers] = useState([]);
  const [products,setProducts] = useState([]);
  const [accounts,setAccounts] = useState([]);
  const [drafts,setDrafts] = useState([]);
  const [history,setHistory] = useState(null);
  const [filters,setFilters] = useState({search:"",start:"",end:"",supplier_id:""});
  const [form,setForm] = useState(newDraft);
  const [preview,setPreview] = useState(null);
  const [search,setSearch] = useState("");
  const [barcode,setBarcode] = useState("");
  const [draft,setDraft] = useState(null);
  const [detail,setDetail] = useState(null);
  const [payment,setPayment] = useState(newPayment);
  const [receiptPayment,setReceiptPayment] = useState(newPayment);
  const [payAtReceipt,setPayAtReceipt] = useState(false);
  const [receivePart,setReceivePart] = useState(false);
  const [receivedLines,setReceivedLines] = useState({});
  const [returnForm,setReturn] = useState({item_id:"",quantity:"",unit:"",reason:""});
  const [decisionReason,setDecisionReason] = useState("");
  const [status,setStatus] = useState("");
  const credit = detail?.outstanding;
  const receiptCash = payAtReceipt && receiptPayment.method === "CASH" ? paisa(receiptPayment.amount) : 0;
  const receiptTotal = draft ? paisa(draft.quote.total) : null;
  const updateForm = patch => { setForm(current => ({...current,...patch})); setPreview(null); };
  const editLine = (index,patch) => updateForm({lines:form.lines.map((line,i) => i===index ? {...line,...patch} : line)});
  const choices = search.trim() ? products.filter(row => [row.name,row.name_urdu,row.barcode].some(value => value?.toLowerCase().includes(search.trim().toLowerCase()))).slice(0,12) : [];
  async function searchHistory(cursor) {
    const params = Object.fromEntries(Object.entries(filters).filter(([,value]) => value));
    setHistory((await api.get("/purchases",{params:{...params,before_id:cursor}})).data);
  }
  async function load() {
    const [s,p,d,a] = await Promise.all([api.get("/suppliers"),api.get("/products"),api.get("/purchases/drafts"),
      can("supplier_payments") ? api.get("/purchases/funds-accounts") : {data:[]}]);
    setSuppliers(s.data); setProducts(p.data.filter(row => row.product_type!=="SERVICE"));
    setDrafts(d.data); setAccounts(a.data); await searchHistory();
  }
  const initialize=useEffectEvent(()=>task.run(load));
  useEffect(() => { if (allowed) initialize(); },[allowed]);
  function add(product) {
    setForm(current => current.lines.some(line => line.product_id===product.id) ? current : {...current,
      lines:[...current.lines,{product_id:product.id,quantity:"",unit:product.unit,unit_cost:""}]});
    setSearch(""); setPreview(null);
  }
  async function scan(value) {
    setBarcode("");
    await task.run(async () => {
      const {data} = await api.get("/inventory/barcode",{params:{barcode:value.trim()}});
      if (data.product_type==="SERVICE") throw {response:{data:{error:{message:"Grinding services cannot be purchased as inventory."}}}};
      add(data);
    });
  }
  async function openPurchase(id) {
    setDetail((await api.get("/purchases/"+id)).data);
  }
  function changeDetail(id) { setPayment(newPayment()); setReturn({item_id:"",quantity:"",unit:"",reason:""}); setDecisionReason(""); return openPurchase(id); }
  if (!allowed) return <section className="panel"><h1><T>{"Purchases"}</T></h1><p><T>{"Purchase access requires an explicit grant."}</T></p></section>;
  return <div className="purchase-page">
    <section className="panel">
      <h1><T>{"Purchases "}</T><small lang="ur" dir="rtl">خریداری</small></h1>
      <p>{employee.branches.find(branch => branch.id===currentBranch())?.name}</p>
      <ErrorMessage task={task} />{status && <p role="status"><T>{status}</T></p>}
      {can("purchase_entry") && <form onSubmit={event => {
        event.preventDefault();
        task.run(async () => {
          const data = {...form,supplier_id:Number(form.supplier_id)};
          if (event.nativeEvent.submitter?.value === "save") {
            await task.post("/purchases/drafts",data); setForm(newDraft()); setPreview(null); setStatus("Draft saved. Stock has not changed."); await load();
          } else setPreview((await task.post("/purchases/quote",data)).data);
        });
      }}>
        <fieldset disabled={task.busy} className="purchase-fields">
          <legend><T>{"New purchase draft "}</T><span lang="ur" dir="rtl">نئی خریداری</span></legend>
          <label><T>{"Supplier"}</T><select required value={form.supplier_id} onChange={event => updateForm({supplier_id:event.target.value})}>
            <option value=""><T>{"Choose supplier"}</T></option>{suppliers.filter(row => row.active).map(row => <option key={row.id} value={row.id}>{row.name}</option>)}
          </select></label>
          {input("Purchase date",form.purchase_date,value => updateForm({purchase_date:value}),{type:"date",required:true})}
          {input("Supplier invoice",form.invoice,value => updateForm({invoice:value}),{required:true})}
          {input("Discount (PKR)",form.discount,value => updateForm({discount:value}),{inputMode:"decimal",required:true})}
          {input("Freight or acquisition costs (PKR)",form.freight,value => updateForm({freight:value}),{inputMode:"decimal",required:true})}
          {input("Notes",form.notes,value => updateForm({notes:value}))}
          {input("Search merchandise",search,setSearch)}
          <label><T>{"Scan barcode"}</T><BarcodeInput value={barcode} onChange={event => setBarcode(event.target.value)} onScan={scan} /></label>
          {choices.map(product => <button key={product.id} type="button" className="secondary-btn" onClick={() => add(product)}>{product.name} {product.name_urdu}</button>)}
        </fieldset>
        {form.lines.map((line,index) => {
          const product = products.find(row => row.id===line.product_id);
          if (!product) return null;
          return <fieldset disabled={task.busy} key={line.product_id} className="purchase-fields">
            <legend>{product.name} {product.pack_size && `· ${formatQuantity(product.pack_size)} ${product.pack_unit} per ${product.unit}`}</legend>
            {input("Quantity",line.quantity,value => editLine(index,{quantity:value}),{required:true,inputMode:"decimal"})}
            <label><T>{"Quantity unit"}</T><select value={line.unit} onChange={e => editLine(index,{unit:e.target.value})}>
              {(units[product.unit] || [product.unit]).map(unit => <option key={unit} value={unit}><T>{unit}</T></option>)}
            </select></label>
            {input(`Cost per ${product.unit} (PKR)`,line.unit_cost,value => editLine(index,{unit_cost:value}),{required:true,inputMode:"decimal"})}
            {preview && <p><T>{"Line "}</T>{formatPrice(preview.lines[index].subtotal)}<T>{" · Allocated acquisition "}</T>{formatPrice(preview.lines[index].acquisition)}</p>}
            <button type="button" className="secondary-btn" onClick={() => updateForm({lines:form.lines.filter((_,i) => i!==index)})}><T>{"Remove line"}</T></button>
          </fieldset>;
        })}
        {preview && <p><T>{"Total "}</T>{formatPrice(preview.total)}</p>}
        <button className="secondary-btn" disabled={task.busy || !form.lines.length}><T>{"Preview total"}</T></button>{" "}
        <button className="primary-btn" value="save" disabled={task.busy || !preview}><T>{"Save Draft"}</T></button>
      </form>}
    </section>
    <section className="panel">
      <h2><T>{"Awaiting goods receipt"}</T></h2>
      <ul>{drafts.map(row => <li key={row.id}><button className="secondary-btn" disabled={task.busy} onClick={() => task.run(async () => {
        const body = Object.fromEntries(Object.entries(row).filter(([key])=>!["id","received"].includes(key)));
        setDraft({...row,quote:(await task.post("/purchases/quote",body)).data}); setReceiptPayment(newPayment()); setPayAtReceipt(false); setReceivePart(false); setReceivedLines({});
      })}>{row.invoice} · {suppliers.find(s => s.id===row.supplier_id)?.name} · {row.purchase_date}</button></li>)}</ul>
      {draft && <form onSubmit={event => {
        event.preventDefault();
        task.run(async () => {
          const {data} = await task.post(`/purchases/drafts/${draft.id}/receive`,{
            payment:payAtReceipt ? billing(receiptPayment) : null,
            lines:receivePart ? draft.lines.filter(line => receivedLines[line.product_id]).map(line => ({
              product_id:line.product_id, quantity:receivedLines[line.product_id], unit:line.unit
            })) : null
          });
          setDraft(null); setStatus("Goods received. Stock and supplier balances updated."); await load(); await changeDetail(data.id);
        });
      }}>
        <h3>{draft.invoice} · {formatPrice(draft.quote.total)}</h3>
        <ul>{draft.lines.map((line,index) => <li key={line.product_id}>{products.find(row => row.id===line.product_id)?.name} · {line.quantity} {line.unit} · {formatPrice(draft.quote.lines[index].subtotal)}</li>)}</ul>
        {can("goods_receipt") && <fieldset disabled={task.busy}>
          <label><input type="checkbox" checked={receivePart} onChange={e => {
            setReceivePart(e.target.checked); setPayAtReceipt(false);
          }} /><T>{"Receive selected quantities"}</T></label>
          {receivePart && draft.lines.map(line => {
            const product = products.find(row => row.id === line.product_id);
            return input(`Receive ${product?.name || line.product_id} (${line.unit})`,receivedLines[line.product_id] || "",
              value => setReceivedLines({...receivedLines,[line.product_id]:value}),{inputMode:"decimal"});
          })}
          {Object.entries(draft.received || {}).map(([id,value]) => {
            const product = products.find(row => row.id === Number(id));
            return <p key={id}><T>{"Already received "}</T>{quantity(value)} {product?.unit} ? {product?.name}</p>;
          })}
          {receivePart && <p><T>{"The receipt total follows the selected quantities. Payments can be recorded after receipt."}</T></p>}
          {can("supplier_payments") && !receivePart && !Object.keys(draft.received || {}).length && <label><input type="checkbox" checked={payAtReceipt} onChange={event => setPayAtReceipt(event.target.checked)} /><T>{"Record a payment with receipt"}</T></label>}
          {payAtReceipt && <PaymentFields accounts={accounts} payment={receiptPayment} setPayment={setReceiptPayment} />}
          {!receivePart && !Object.keys(draft.received || {}).length && <p><T>{"Payable after receipt "}</T><T>{receiptCash !== null && receiptTotal >= receiptCash
            ? formatPrice(((receiptTotal - receiptCash) / 100).toFixed(2)) : "?"}</T></p>}
          {payAtReceipt && receiptPayment.method !== "CASH" && <p><T>{"Digital payments reduce the payable balance after verification."}</T></p>}
          <button className="primary-btn" disabled={receivePart && !Object.values(receivedLines).some(Boolean)}><T>{"Confirm Goods Receipt"}</T></button>
        </fieldset>}
      </form>}
    </section>
    <section className="panel">
      <h2><T>{"Purchase History "}</T><small lang="ur" dir="rtl">خریداری کی تفصیل</small></h2>
      <form onSubmit={event => { event.preventDefault(); task.run(() => searchHistory()); }}>
        <fieldset className="purchase-fields" disabled={task.busy}>
          {input("Search invoices",filters.search,value => setFilters({...filters,search:value}))}
          {input("From",filters.start,value => setFilters({...filters,start:value}),{type:"date"})}
          {input("To",filters.end,value => setFilters({...filters,end:value}),{type:"date"})}
          <label><T>{"Supplier"}</T><select value={filters.supplier_id} onChange={e => setFilters({...filters,supplier_id:e.target.value})}>
            <option value=""><T>{"All suppliers"}</T></option>{suppliers.map(row => <option key={row.id} value={row.id}>{row.name}</option>)}
          </select></label>
          <button className="secondary-btn"><T>{"Apply Filters"}</T></button>
        </fieldset>
      </form>
      <div className="purchase-table"><table><thead><tr>{["Purchase","Supplier","Branch","Date","Total","Paid","Due","Status","Employee"].map(title => <th key={title}><T>{title}</T></th>)}</tr></thead>
        <tbody>{history?.records.map(row => <tr key={row.id}>
          <td><button className="secondary-btn" onClick={() => task.run(() => changeDetail(row.id))}><T>{"PUR-"}</T>{row.id}</button></td>
          {[row.supplier,row.branch,row.purchase_date,formatPrice(row.total),formatPrice(row.paid),formatPrice(row.outstanding),row.status,row.employee].map((value,index) => <td key={index}>{value}</td>)}
        </tr>)}</tbody></table></div>
      {history?.next_before_id && <button className="secondary-btn" onClick={() => task.run(() => searchHistory(history.next_before_id))}><T>{"Older Purchases"}</T></button>}
    </section>
    {detail && <section className="panel purchase-detail">
      <div className="purchase-print">
        <h2>{business.name}<T>{" · PUR-"}</T>{detail.id}</h2>
        <p>{detail.supplier} · {detail.branch} · {detail.purchase_date}<T>{" · Invoice "}</T>{detail.invoice} · {detail.employee}</p>
        <p><T>{"Total "}</T>{formatPrice(detail.total)}<T>{" · Paid "}</T>{formatPrice(detail.paid)}<T>{" · Pending "}</T>{formatPrice(detail.pending)}<T>{" · Due "}</T>{formatPrice(credit)}<T>{" · Refund due "}</T>{formatPrice(detail.refund_due)}</p>
        <ul>{detail.lines.map(line => <li key={line.id}>{line.product_name} · {quantity(line.quantity)} {line.unit} · {formatPrice(line.base_cost)}<T>{" per "}</T>{line.unit}<T>{" · Acquisition "}</T>{formatPrice(line.acquisition)}
          <br /><T>{"Latest cost "}</T>{formatPrice(line.latest_cost)}<T>{" · Weighted average "}</T><T>{line.average_cost ? formatPrice(line.average_cost) : "Unavailable at zero stock"}</T>
          {line.selling_below_cost && <strong className="error"><T>{" · Selling price is below weighted average cost"}</T></strong>}</li>)}</ul>
        <ul>{detail.returns.map(row => <li key={row.id}><T>{"Return · "}</T>{detail.lines.find(line => line.id===row.item_id)?.product_name} · {quantity(row.quantity)}<T>{" · Credit "}</T>{formatPrice(row.credit)} · {row.reason}</li>)}</ul>
        <ul>{detail.payments.map(row => <li key={row.id}><T>{methods[row.method]}</T> · {row.account_name} · {formatPrice(row.amount)} · <T>{row.status}</T> {row.reference} {row.decision_reason}</li>)}</ul>
      </div>
      <button className="secondary-btn" onClick={() => window.print()}><T>{"Print Purchase"}</T></button>{" "}
      <button className="secondary-btn" onClick={() => setDetail(null)}><T>{"Close Details"}</T></button>
      {can("supplier_payments") && <>
        {Number(credit)>Number(detail.pending) && <form onSubmit={event => { event.preventDefault(); task.run(async () => {
          await task.post(`/purchases/${detail.id}/payments`,billing(payment)); setPayment(newPayment()); await openPurchase(detail.id); await searchHistory();
        }); }}><fieldset disabled={task.busy}><legend><T>{"Record supplier payment"}</T></legend><PaymentFields {...{accounts,payment,setPayment}} /><button className="primary-btn"><T>{"Record Payment"}</T></button></fieldset></form>}
        {detail.payments.some(row => row.status==="PENDING") && <fieldset disabled={task.busy}><legend><T>{"Review outgoing transfers"}</T></legend>
          {input("Decision reason",decisionReason,setDecisionReason)}
          {detail.payments.filter(row => row.status==="PENDING").map(row => <p key={row.id}>{row.reference} · {formatPrice(row.amount)}{" "}
            {["VERIFIED","REJECTED"].map(decision => <button key={decision} className="secondary-btn" disabled={!decisionReason.trim()} onClick={() => task.run(async () => {
              await task.post(`/purchases/${detail.id}/payments/${row.id}/decision`,{decision,reason:decisionReason}); setDecisionReason(""); await openPurchase(detail.id); await searchHistory();
            })}><T>{decision==="VERIFIED" ? "Confirm Transfer Checked" : "Reject Transfer"}</T></button>)}</p>)}
        </fieldset>}
      </>}
      {can("purchase_returns") && <form onSubmit={event => { event.preventDefault(); task.run(async () => {
        await task.post(`/purchases/${detail.id}/returns`,{...returnForm,item_id:Number(returnForm.item_id)}); await changeDetail(detail.id); await searchHistory();
      }); }}>
        <fieldset disabled={task.busy} className="purchase-fields"><legend><T>{"Record purchase return"}</T></legend>
          <label><T>{"Product"}</T><select required value={returnForm.item_id} onChange={e => {
            const line = detail.lines.find(row => row.id===Number(e.target.value)); setReturn({...returnForm,item_id:e.target.value,unit:line?.unit || ""});
          }}><option value=""><T>{"Choose product"}</T></option>{detail.lines.map(row => <option key={row.id} value={row.id}>{row.product_name}</option>)}</select></label>
          <label><T>{"Unit"}</T><select required value={returnForm.unit} onChange={e => setReturn({...returnForm,unit:e.target.value})}>
            {(units[detail.lines.find(row => row.id===Number(returnForm.item_id))?.unit] || [returnForm.unit]).map(unit => <option key={unit} value={unit}><T>{unit}</T></option>)}
          </select></label>
          {input("Return quantity",returnForm.quantity,value => setReturn({...returnForm,quantity:value}),{required:true,inputMode:"decimal"})}
          {input("Return reason",returnForm.reason,value => setReturn({...returnForm,reason:value}),{required:true})}
          <button className="primary-btn"><T>{"Record Return"}</T></button>
        </fieldset>
      </form>}
    </section>}
  </div>;
}
