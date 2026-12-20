// text-localized
import {T} from "../ui/Language";
import { AllocationFields, HeldInvoiceActions, allocationsReady, emptyAllocation, methods, serializeAllocations } from "./PaymentFields";
import { useEffectEvent, useEffect, useRef, useState } from "react";
import BarcodeInput from "../components/BarcodeInput";
import { useOutletContext } from "react-router-dom";
import { business } from "../business";
import api from "../services/api";
import { DEFAULT_HARDWARE_SETTINGS, loadHardwareSettings } from "../hardwareSettings.js";
import { formatPrice } from "./inventoryPresentation";
import { paisa } from "./inventoryValidation";
import "./PointOfSale.css";
import {per100g,soldInGrams,weightText} from './posTerminalModel';
import SaleScreen from './SaleScreen';
import {fromThousandths,rs,thousandths} from './simpleFormat';
import {onSpokenItem} from '../voice/voiceBill';
import ReceiptBarcode from './ReceiptBarcode.jsx';
import {Link,useLocation} from "react-router-dom";
import {Banknote,Wallet,Landmark,Split,BookOpen} from "lucide-react";

const pkt = new Intl.DateTimeFormat("en-PK", { dateStyle: "medium", timeStyle: "short", timeZone: "Asia/Karachi" });
const issue = failure => failure.response?.data?.error?.code==='insufficient_stock'
  ? 'Insufficient stock. / \u0627\u0633\u0679\u0627\u06a9 \u06a9\u0645 \u06c1\u06d2\u06d4'
  : failure.response?.data?.error?.message || 'Cannot reach the local store system. / \u0631\u0627\u0628\u0637\u06c1 \u0646\u06c1\u06cc\u06ba \u06c1\u0648 \u0633\u06a9\u0627';

function Receipt({ sale, onClose, accounts, canRelease, onResult, defaultPaper, training, fresh, inGrams }) {
  const receiptDialog=useRef(null);
  useEffect(()=>{receiptDialog.current?.showModal();},[]);
  const [paper, setPaper] = useState(defaultPaper);
  const [printError, setPrintError] = useState("");
  const printReceipt = () => {
    setPrintError("");
    try { window.print(); }
    catch { setPrintError("Could not open printing. Sale saved; retry Print. / پرنٹ نہیں کھل سکا۔ فروخت محفوظ ہے، دوبارہ پرنٹ کریں۔"); }
  };
  const paymentMethod = sale.payments?.length
    ? [...new Set(sale.payments.map(payment => methods[payment.method] || payment.method))].join(" / ")
    : methods[sale.payment_method] || sale.payment_method;
  const paperClass = paper === "a4" ? "a4" : paper;
  return <dialog ref={receiptDialog} className="pos-receipt-panel terminal-receipt-dialog" aria-label="Sale receipt" onCancel={onClose}>
    <div className="pos-toolbar">
      <button type="button" className="primary-btn receipt-print" onClick={printReceipt}><T>{"Print receipt"}</T></button>
      <button type="button" className="secondary-btn receipt-next" onClick={onClose}><T>{fresh ? "Next customer" : "Close"}</T></button>
      <label><T>{"Receipt layout "}</T><select value={paper} onChange={e => setPaper(e.target.value)}>
        <option value="58"><T>{"58 mm"}</T></option><option value="80"><T>{"80 mm"}</T></option><option value="a4"><T>{"A4"}</T></option>
      </select></label>
    </div>
    {fresh && sale.status !== "HELD" && <p className="receipt-change"><T>Sale saved.</T>{Number(sale.change_returned) > 0 && <> <T>Give change</T> <strong>{rs(sale.change_returned)}</strong></>}</p>}
    {printError && <p className="error" role="alert">{printError}</p>}
    <HeldInvoiceActions key={sale.id} {...{sale, accounts, canRelease, onResult}} />
    <article className={`pos-receipt pos-receipt--${paperClass}`}>
      {training&&<small className="receipt-training">Sample records — not live</small>}
      <h2>{business.name}</h2><p lang="ur" dir="rtl">{business.nameUrdu}</p>
      <p>{sale.receipt_contact && <>{sale.receipt_contact}<br/></>}{sale.branch_name}<br />{sale.invoice_number}<br />{pkt.format(new Date(sale.created_at))}<br /><T>{"Operator: "}</T>{sale.cashier_name}</p>
      <ul>{sale.items.map((item, i) => <li key={i}>
        <strong>{item.name}</strong> {item.name_urdu && <span lang="ur" dir="rtl">{item.name_urdu}</span>}
        <span>{inGrams(item) ? <>{weightText(item.quantity)} × {formatPrice(per100g(item.selling_price))} / 100 g</> : <>{item.quantity} {item.unit} × {formatPrice(item.selling_price)} / {item.unit}</>}</span>
        <b>{formatPrice(item.line_total)}</b>
      </li>)}</ul>
      <dl><dt><T>{"Total payable"}</T></dt><dd>{formatPrice(sale.total)}</dd>
        <dt><T>{"Payment method"}</T></dt><dd><T>{paymentMethod}</T></dd>
        <dt><T>{"Payment status"}</T></dt><dd><T>{sale.invoice_payment_status?.replaceAll("_", " ")}</T></dd>
        {sale.status === "HELD" && <><dt><T>{"Goods"}</T></dt><dd><T>{"Held"}</T></dd></>}
        {(sale.payments?.length>1||sale.payments?.[0]?.method!=='CASH')&&sale.payments?.map((payment, index) => <div className="receipt-allocation" key={index}>
          <dt><T>{methods[payment.method]}</T> {payment.account_hint}</dt><dd>{formatPrice(payment.amount)} · <T>{payment.status.replaceAll("_", " ")}</T></dd>
        </div>)}
        {Number(sale.pending_amount)>0&&<><dt><T>{"Pending verification"}</T></dt><dd>{formatPrice(sale.pending_amount)}</dd></>}
        {Number(sale.refunded_amount)>0 && <><dt><T>{"Refunds confirmed"}</T></dt><dd>{formatPrice(sale.refunded_amount)}</dd></>}
        {(sale.credit_due_date||Number(sale.outstanding_amount)>0)&&<><dt><T>{"Outstanding"}</T></dt><dd>{formatPrice(sale.outstanding_amount)}</dd></>}
        {Number(sale.cash_received)>0&&<><dt><T>{"Cash received"}</T></dt><dd>{formatPrice(sale.cash_received)}</dd></>}
        {sale.credit_due_date&&<><dt><T>{"Udhaar due date / ادھار کی تاریخ"}</T></dt><dd>{sale.credit_due_date}</dd></>}
        {Number(sale.cash_received)>0&&<><dt><T>{"Change returned"}</T></dt><dd>{formatPrice(sale.change_returned)}</dd></>}</dl>
      {sale.receipt_barcode&&<ReceiptBarcode value={sale.receipt_barcode}/>}
      <p><T>{"Thank you! "}</T><span lang="ur" dir="rtl">شکریہ</span></p>
    </article>
  </dialog>;
}

export default function PointOfSale() {
  const employee = useOutletContext();
  const allowed = employee.permissions.includes("pos");
  const branch = api.defaults.headers.common["X-Branch-Id"];
  const storageKey = `cheema-pending-sale:${api.defaults.baseURL}:${employee.id}:${branch}`;
  const [hardwareConfiguration] = useState(() => {
    try { return { settings: loadHardwareSettings(branch), error: "" }; }
    catch {
      return { settings: DEFAULT_HARDWARE_SETTINGS,
        error: "Saved hardware settings could not be loaded. Using Enter scan termination and the default 80 mm receipt." };
    }
  });
  const [products, setProducts] = useState([]);
  const [loaded, setLoaded] = useState(false);
  // An unfinished bill survives moving to another page, until it is sold or cleared.
  const cartKey = storageKey + ":bill";
  const [cart, setCart] = useState(() => {
    try { const saved = JSON.parse(sessionStorage.getItem(cartKey)); return Array.isArray(saved) ? saved : []; }
    catch { return []; }
  });
  useEffect(() => { try { sessionStorage.setItem(cartKey, JSON.stringify(cart)); } catch { /* The bill still works on this page. */ } }, [cartKey, cart]);
  const [fresh, setFresh] = useState(false);
  const [otherWays, setOtherWays] = useState(false);
  const [term, setTerm] = useState("");
  const [accounts, setAccounts] = useState([]);
  const [cashAccount, setCashAccount] = useState("");
  const [split, setSplit] = useState(false);
  const [paymentChoice,setPaymentChoice]=useState("CASH");
  const [credit, setCredit] = useState(false);
  const [customers, setCustomers] = useState([]);
  const [creditCustomer, setCreditCustomer] = useState("");
  const [overrideReason, setOverrideReason] = useState("");
  const [allocations, setAllocations] = useState(() => [emptyAllocation("JAZZCASH")]);
  const [cash, setCash] = useState("");
  const [quote, setQuote] = useState(null);
  const [priceReview, setPriceReview] = useState(false);
  const [error, setError] = useState(hardwareConfiguration.error);
  const [sale, setSale] = useState(null);
  const [busy, setBusy] = useState(false);
  const [notice,setNotice]=useState('');
  const [scanning,setScanning]=useState(0);
  const scansInFlight=useRef(0), billEpoch=useRef(0);
  const [pending, setPending] = useState(() => {
    try { return JSON.parse(localStorage.getItem(storageKey)); }
    catch { return null; }
  });
  const route=useLocation();
  const view = route.pathname==="/receipts"?"history":"register";
  const [history, setHistory] = useState([]);
  const hardwareSettings = hardwareConfiguration.settings;
  const [cursor, setCursor] = useState(null);
  const [invoice, setInvoice] = useState("");
  const [day, setDay] = useState("");
  const barcodeRef = useRef(null);
  const submitting = useRef(false);
  const scans = useRef(Promise.resolve());

  function loadCatalogue() {
    return Promise.all([api.get("/products", { timeout: 10000 }), api.get("/payments/accounts", { timeout: 10000 })])
      .then(([{ data }, { data: branchAccounts }]) => {
        setProducts(data); setAccounts(branchAccounts); setLoaded(true);
        setCashAccount(current => branchAccounts.some(account => account.id === Number(current))
          ? current : String(branchAccounts.find(account => account.method === "CASH")?.id ?? ""));
      })
      .catch(failure => setError(issue(failure)));
  }

  useEffect(() => {
    if (allowed) loadCatalogue();
  }, [allowed]);

  useEffect(() => {
    if (view === "register" && !sale && loaded && (!document.activeElement || document.activeElement===document.body || document.activeElement.closest('.sidebar'))) barcodeRef.current?.focus();
  }, [view, sale, loaded]);

  const lines = cart.map(({ product, quantity, unit, price }) => ({
    product_id: product.id, quantity: String(quantity), unit, expected_price: price
  }));
  const signature = JSON.stringify(lines);
  const confirmedQuote = quote?.signature === signature ? quote : null;
  const totalPaisa = confirmedQuote ? paisa(confirmedQuote.total) : null;
  // Leaving the cash box empty means the customer paid the exact amount.
  const receivedPaisa = cash.trim() || credit ? paisa(cash) : totalPaisa;
  const cashReady = totalPaisa !== null && receivedPaisa !== null && receivedPaisa >= totalPaisa;
  const allocatedPaisa = split ? allocations.reduce((sum,row) => sum + (paisa(row.amount) ?? 0),0) : (receivedPaisa ?? 0);
  const creditReady = Boolean(creditCustomer) && totalPaisa !== null && allocatedPaisa < totalPaisa
    && (split ? allocationsReady(allocations, allocatedPaisa) :
      (!cash.trim() || (receivedPaisa !== null && receivedPaisa >= 0 && (!receivedPaisa || cashAccount))));
  const paymentReady = credit ? creditReady : split ? allocationsReady(allocations, totalPaisa) : cashReady && Boolean(cashAccount);
  const hasDigital = split && allocations.some(row => row.method !== "CASH");
  async function toggleCredit(enabled){
    setCredit(enabled);setCreditCustomer("");setOverrideReason("");setCash("");
    if(enabled){
      try{setCustomers((await api.get("/udhaar/options")).data);}
      catch(failure){setError(issue(failure));}
    }
  }
  function choosePayment(method){
    setPaymentChoice(method);
    if(credit!==(method==="UDHAAR"))toggleCredit(method==="UDHAAR");
    setSplit(!["CASH","UDHAAR"].includes(method));
    if(method==="CASH"||method==="UDHAAR")return;
    if(method==="SPLIT"){setAllocations([emptyAllocation("CASH"),emptyAllocation("JAZZCASH")]);return;}
    const choices=accounts.filter(a=>a.method===method);
    setAllocations([{...emptyAllocation(method),account_id:choices.length===1?String(choices[0].id):"",
      amount:confirmedQuote?.total||""}]);
  }
  useEffect(()=>{
    if(!credit&&confirmedQuote&&["JAZZCASH","EASYPAISA","BANK_TRANSFER"].includes(paymentChoice)){
      setAllocations(rows=>rows.length===1?[{...rows[0],amount:confirmedQuote.total}]:rows);
    }
  },[confirmedQuote,paymentChoice,credit]);
  // Udhaar and online payments need one more box filled in, so bring it into view.
  useEffect(()=>{
    if(paymentChoice==="CASH")return;
    const bill=document.querySelector('.sale-bill');
    if(bill&&bill.scrollHeight>bill.clientHeight)bill.scrollTop=bill.scrollHeight;
    else document.querySelector('.sale-payment')?.scrollIntoView({block:'nearest'});
  },[paymentChoice]);
  const openHistory=useEffectEvent(()=>loadHistory());
  useEffect(()=>{if(view==="history"&&allowed)openHistory();},[view,allowed]);

  useEffect(() => {
    if (pending || !cart.length || cart.some(row => !row.quantity || Number(row.quantity) <= 0)) return;
    const controller = new AbortController();
    const timer = setTimeout(async () => {
      try {
        const { data } = await api.post("/pos/quote", { items: JSON.parse(signature) }, { signal: controller.signal, timeout: 10000 });
        if (controller.signal.aborted) return;
        setQuote({ ...data, signature });
      } catch (failure) {
        if (!controller.signal.aborted) { setError(issue(failure)); setQuote(null); }
      }
    }, 140);
    return () => { clearTimeout(timer); controller.abort(); };
  }, [signature, pending, cart]);

  const currentPriceChanged = confirmedQuote?.items.some((item, index) =>
    Number(item.selling_price) !== Number(lines[index]?.expected_price));

  // The voice helper may only put a line on the open bill. Returns false when a saved bill is still waiting.
  const addSpoken = useEffectEvent(({product,quantity}) => {
    if (pending || submitting.current) return false;
    setSale(null); setNotice(""); setError("");
    setCart(current => current.some(row => row.product.id === product.id)
      ? current.map(row => row.product.id === product.id ? { ...row, quantity: fromThousandths((thousandths(row.quantity) ?? 0) + thousandths(quantity)) } : row)
      : [...current, { product, price: product.selling_price, quantity, unit: product.unit }]);
    return true;
  });
  useEffect(() => view === "register" && loaded ? onSpokenItem(item => addSpoken(item)) : undefined, [view, loaded]);

  function add(product) {
    if (pending || submitting.current) return;
    setSale(null);
    setNotice("");
    setError("");
    setCart(current => {
      const old = current.find(item => item.product.id === product.id);
      if (old) {
        if (product.product_type !== "PACKAGED") return current;
        return current.map(row => row === old ? { ...row, quantity: String(Number(row.quantity) + 1) } : row);
      }
      return [...current, {
        product, price: product.selling_price,
        quantity: product.product_type === "PACKAGED" ? "1" : "", unit: product.unit
      }];
    });
  }

  function scan(value) {
    if (pending || submitting.current) return;
    const epoch=billEpoch.current;
    scansInFlight.current++;setScanning(scansInFlight.current);
    scans.current = scans.current.then(async () => {
      try {
        if(/^CS-[1-9][0-9]*-[1-9][0-9]*$/.test(value.trim())){
          const {data}=await api.get('/pos/receipts/'+encodeURIComponent(value.trim()),{timeout:10000});
          if(epoch===billEpoch.current){setFresh(false);setSale(data);}
          return;
        }
        const { data } = await api.get("/inventory/barcode", { params: { barcode: value.trim() }, timeout: 10000 });
        const product = products.find(row => row.id === data.id);
        if(epoch===billEpoch.current)add({ ...product, ...data });
      } catch (failure) {
        const code = failure.response?.data?.error?.code;
        if (code === "barcode_not_found") setError("Barcode not found. / بارکوڈ نہیں ملا۔");
        else if (code === "barcode_unavailable_at_branch") setError("This product is unavailable at this branch. / یہ پروڈکٹ اس برانچ میں دستیاب نہیں۔");
        else setError(issue(failure));
      } finally { scansInFlight.current--;setScanning(scansInFlight.current); }
    });
  }

  function update(id, key, value) {
    setError("");
    setCart(current => current.map(row => row.product.id === id ? { ...row, [key]: value } : row));
  }

  function acceptPrices() {
    if (!confirmedQuote) return;
    setCart(current => current.map(row => ({
      ...row, price: confirmedQuote.items.find(item => item.product_id === row.product.id).selling_price
    })));
    setPriceReview(false);
    setError("");
  }

  function finish(data) {
    localStorage.removeItem(storageKey);
    billEpoch.current++;
    setPending(null);
    setCart([]);
    setNotice('');
    setCash(""); setSplit(false); setPaymentChoice("CASH"); setAllocations([emptyAllocation("JAZZCASH")]);
    setCredit(false); setCreditCustomer(""); setOverrideReason("");
    setQuote(null);
    setFresh(true);
    setSale(data);
    setError("");
    loadCatalogue();
  }

  async function sendSale(payload) {
    if (submitting.current) return;
    submitting.current = true;
    setBusy(true);
    setError("");
    try {
      const { data } = await api.post("/pos/sales", payload, { timeout: 10000 });
      finish(data);
    } catch (failure) {
      const status = failure.response?.status;
      const code = failure.response?.data?.error?.code;
      if (status >= 400 && status < 500 && code !== "operation_conflict" && status !== 401) {
        localStorage.removeItem(storageKey);
        setPending(null);
        if (code === "price_changed") {
          setPriceReview(true);
          setQuote(null);
          setCart(current => [...current]);
        }
      }
      setError(issue(failure));
    } finally { submitting.current = false; setBusy(false); }
  }

  function complete() {
    if (!paymentReady || currentPriceChanged || priceReview || pending || submitting.current || scansInFlight.current>0) return;
    const payments = split ? serializeAllocations(allocations) : credit && !receivedPaisa ? [] : [
      { method: "CASH", account_id: Number(cashAccount),
        amount: credit ? (receivedPaisa / 100).toFixed(2) : confirmedQuote.total, cash_received: cash.trim() || confirmedQuote.total }
    ];
    const payload = { operation_id: crypto.randomUUID(), items: lines, payments,
      ...(credit && {credit:{customer_id:Number(creditCustomer),override_reason:overrideReason.trim() || null}}) };
    try {
      localStorage.setItem(storageKey, JSON.stringify(payload));
    } catch {
      setError("This browser could not save the recovery record. Check browser storage before completing the sale.");
      return;
    }
    setPending(payload);
    sendSale(payload);
  }

  async function recover() {
    if (submitting.current) return;
    submitting.current = true;
    setBusy(true);
    setError("");
    try {
      const { data } = await api.get(`/pos/operations/${pending.operation_id}`, { timeout: 10000 });
      finish(data);
    } catch (failure) { setError(issue(failure)); }
    finally { submitting.current = false; setBusy(false); }
  }

  async function loadHistory(next) {
    setError("");
    try {
      const { data } = await api.get("/pos/sales", { params: { invoice, day: day || undefined, before_id: next }, timeout: 10000 });
      setHistory(current => next ? [...current, ...data.sales] : data.sales);
      setCursor(data.next_before_id);
    } catch (failure) { setError(issue(failure)); }
  }

  async function showReceipt(id) {
    try { const { data } = await api.get(`/pos/sales/${id}`, { timeout: 10000 }); setFresh(false); setSale(data); }
    catch (failure) { setError(issue(failure)); }
  }

  if (!allowed) return <p className="error" role="alert"><T>Your account does not have Point of Sale permission.</T></p>;
  function clearBill(){if(scansInFlight.current||submitting.current||!window.confirm('Clear this bill? / بل صاف کریں؟'))return;billEpoch.current++;setCart([]);setQuote(null);setCash('');setSplit(false);setPaymentChoice('CASH');setCredit(false);setCreditCustomer('');setOverrideReason('');setAllocations([emptyAllocation('JAZZCASH')]);setError('');setNotice('');barcodeRef.current?.focus();}
  const receipt=sale&&<Receipt sale={sale} accounts={accounts} canRelease={employee.permissions.includes('verify_payments')} onResult={setSale} onClose={()=>{setSale(null);requestAnimationFrame(()=>barcodeRef.current?.focus());}} defaultPaper={hardwareSettings.receiptPaperWidth} training={employee.training} fresh={fresh} inGrams={item=>products.some(product=>soldInGrams(product)&&(item.barcode?product.barcode===item.barcode:product.name===item.name))}/>;
  const historyContent=(        <div className="panel">
          <form className="pos-toolbar" onSubmit={event => { event.preventDefault(); loadHistory(); }}>
            <label><T>{"Invoice "}</T><BarcodeInput value={invoice} aria-label="Invoice or receipt barcode" onChange={event => setInvoice(event.target.value)} onScan={value=>/^CS-[1-9][0-9]*-[1-9][0-9]*$/.test(value)?scan(value):loadHistory()} acceptTab={hardwareSettings.scannerTerminator==='tab'}/></label>
            <label><T>{"Date (PKT) "}</T><input type="date" value={day} onChange={event => setDay(event.target.value)} /></label>
            <button className="primary-btn"><T>{"Search Sales"}</T></button>
          </form>
          <table className="receipt-list"><thead><tr><th><T>{"Invoice"}</T></th><th><T>{"Time (PKT)"}</T></th><th><T>{"Operator"}</T></th><th><T>{"Total"}</T></th><th><T>{"Payment"}</T></th><th><T>{"Receipt"}</T></th></tr></thead>
            <tbody>{history.map(row => <tr key={row.id}><td>{row.invoice_number}</td><td>{pkt.format(new Date(row.created_at))}</td>
              <td>{row.cashier_name}</td><td>{formatPrice(row.total)}</td><td>{row.payment_method} · {row.invoice_payment_status?.replaceAll("_", " ")}{row.status === "HELD" && " · Goods held"}</td>
              <td><button className="secondary-btn" onClick={() => showReceipt(row.id)}><T>{"View / Reprint"}</T></button></td></tr>)}</tbody></table>
          {!history.length && <p><T>{"No matching sales."}</T></p>}
          {cursor && <button className="secondary-btn" onClick={() => loadHistory(cursor)}><T>{"Load older sales"}</T></button>}
        </div>);
  const pendingContent=pending?(        <div className="panel">
          <h2><T>{"Check pending sale "}</T><small lang="ur" dir="rtl">زیر التوا فروخت</small></h2>
          <p><T>{"The previous sale may have reached the local server. Check its status or retry the same sale."}</T></p>
          <div className="pos-toolbar">
            <button className="primary-btn" disabled={busy} onClick={recover}><T>{"Check Sale Status"}</T></button>
            <button className="secondary-btn" disabled={busy} onClick={() => sendSale(pending)}><T>{"Retry Same Sale"}</T></button>
          </div>
        </div>):null;
  const ways=[["CASH","Cash",Banknote],["JAZZCASH","JazzCash",Wallet],["EASYPAISA","EasyPaisa",Wallet],["UDHAAR","Udhaar",BookOpen]];
  const moreWays=[["BANK_TRANSFER","Bank transfer",Landmark],["SPLIT","Two ways together",Split]];
  const cashAccounts=accounts.filter(account=>account.method==="CASH");
  const single=split&&paymentChoice!=="SPLIT"?allocations[0]:null;
  const singleAccounts=single?accounts.filter(account=>account.method===single.method):[];
  const setSingle=patch=>setAllocations([{...single,...patch}]);
  const payment=<div className="sale-payment">
    <div className="sale-ways" role="group" aria-label="Payment method">
      {[...ways,...(otherWays?moreWays:[])].map(([key,label,Icon])=><button type="button" key={key} aria-pressed={paymentChoice===key} disabled={busy} onClick={()=>choosePayment(key)}>
        <Icon size={22} aria-hidden="true"/><T>{label}</T></button>)}
    </div>
    {!otherWays&&<button type="button" className="sale-other" onClick={()=>setOtherWays(true)}><T>Other ways to pay</T></button>}
    {paymentChoice==="SPLIT"&&split&&<AllocationFields rows={allocations} onChange={setAllocations} accounts={accounts} disabled={busy}/>}
    {single&&<>
      {!singleAccounts.length&&<p className="error"><T>The owner has not added this account yet.</T></p>}
      {singleAccounts.length>1&&<label><T>Account</T><select value={single.account_id} onChange={event=>setSingle({account_id:event.target.value})}>
        <option value="">—</option>{singleAccounts.map(account=><option key={account.id} value={account.id}>{account.name}</option>)}</select></label>}
      <label><T>Transaction ID from the message</T><input value={single.transaction_reference} maxLength={100} autoComplete="off" onChange={event=>setSingle({transaction_reference:event.target.value})}/></label>
      <p className="simple-hint"><T>Keep the goods until the owner confirms this payment.</T></p>
    </>}
    {credit&&<label><T>Customer</T><select value={creditCustomer} onChange={event=>setCreditCustomer(event.target.value)}>
      <option value="">—</option>{customers.map(item=><option key={item.id} value={item.id}>{item.name} / {item.phone}</option>)}</select></label>}
    {credit&&employee.permissions.includes("credit_manage")&&<Link to="/customers"><T>Add a new customer</T></Link>}
    {!split&&<>
      {cashAccounts.length>1&&<label><T>Cash register</T><select value={cashAccount} onChange={event=>setCashAccount(event.target.value)}>
        {cashAccounts.map(account=><option key={account.id} value={account.id}>{account.name}</option>)}</select></label>}
      {loaded&&!cashAccounts.length&&!credit&&<p className="error"><T>Ask the owner to configure a cash register for this branch.</T></p>}
      <label><T>{credit?"Cash paid now (optional)":"Cash from customer (optional)"}</T><input inputMode="decimal" autoComplete="off" value={cash} onChange={event=>setCash(event.target.value)}/></label>
    </>}
    {credit&&employee.permissions.includes("credit_manage")&&<details><summary><T>Allow more than the customer limit</T></summary>
      <label><T>Reason</T><input maxLength={200} value={overrideReason} onChange={event=>setOverrideReason(event.target.value)}/></label></details>}
    {(currentPriceChanged||priceReview)&&<div className="error" role="alert"><T>Prices changed. Check the new total.</T>
      {confirmedQuote&&<ul>{confirmedQuote.items.filter(item=>Number(item.selling_price)!==Number(lines.find(line=>line.product_id===item.product_id)?.expected_price))
        .map(item=><li key={item.product_id}>{item.name}: {rs(item.selling_price)} / {item.unit}</li>)}</ul>}
      <button type="button" className="secondary-btn" disabled={!confirmedQuote} onClick={acceptPrices}><T>Use the new prices</T></button></div>}
    <div className="sale-foot">
      {!split&&!credit&&cash.trim()&&totalPaisa!==null&&receivedPaisa!==null&&<p className={`sale-change${receivedPaisa<totalPaisa?" sale-short":""}`}>
        <span><T>{receivedPaisa<totalPaisa?"Still short":"Give change"}</T></span><strong>{rs(Math.abs(receivedPaisa-totalPaisa)/100)}</strong></p>}
      {!split&&credit&&totalPaisa!==null&&<p className="sale-change"><span><T>Udhaar</T></span><strong>{rs(Math.max(0,totalPaisa-allocatedPaisa)/100)}</strong></p>}
      <button type="button" className="sale-finish" disabled={!paymentReady||currentPriceChanged||priceReview||busy||scanning>0} onClick={complete}>
      <T>{busy?"Saving…":hasDigital?"Save bill and hold goods":"Finish sale"}</T></button>
    </div>
  </div>;
  return <section className="pos-page">
    {receipt}
    {view==='history'?<><header className="simple-heading"><h1><T>Receipts</T></h1></header>{error&&<p className="error" role="alert"><T>{error}</T></p>}{historyContent}</>:
      pendingContent?<>{error&&<p className="error" role="alert"><T>{error}</T></p>}{pendingContent}</>:
      <SaleScreen {...{branch,barcodeRef,scan,hardwareSettings,loaded,products,term,setTerm,add,cart,update,clearBill,confirmedQuote,error,notice,setError,payment,scanning,busy}}
        remove={id=>setCart(current=>current.filter(row=>row.product.id!==id))}/>}
  </section>;
}
