// text-localized
import {T} from "../ui/Language";
import {useEffect, useState} from "react";
import {Link, useOutletContext} from "react-router-dom";
import {CheckCircle2, Circle, ClipboardCheck, Download, ArrowUpRight, FileSpreadsheet, ShieldCheck} from "lucide-react";
import api from "../services/api";
import "./BusinessSetup.css";

const sections = {
  business:["Business information","کاروباری معلومات","Check the trading names in both languages. Use a business contact only."],
  branch:["Branch & device","شاخ اور کمپیوٹر","Verify the branch, location and local computer label. This does not enroll a device.","synchronization"],
  backup:["Backup configuration","بیک اپ","Configure encryption, confirm offline recovery access and rehearse a backup before importing.","backup-recovery"],
  catalogue:["Product catalogue","مصنوعات","Use VERIFIED only after checking each sticker, unit and price. Loose goods use WEIGHT_OR_VOLUME with kg or litre. PACKAGED uses piece, bottle or packet. Grinding uses SERVICE and kg. Link a shared product by existing_product_id.","inventory"],
  inventory:["Opening inventory","ابتدائی اسٹاک","Reconcile counted quantity × purchase price with carrying value. Stock entered through the catalogue is already posted. Never enter it twice.","inventory"],
  employees:["Employees & payroll","ملازمین اور تنخواہ","Check role, grants, attendance, pay, outstanding salary and advances. Create individual logins only through employee management.","employees"],
  accounts:["Receiving accounts","وصولی کے کھاتے","Identify each cash drawer, wallet and bank using a short internal reference. No passwords, PINs or full account numbers.","payments"],
  customers:["Customers","گاہک","Verify payment terms, limits and the individual opening receivables against evidence.","customers"],
  suppliers:["Suppliers","سپلائر","Check unpaid invoices per supplier before approving a branch total.","suppliers"],
  balances:["Opening balances","ابتدائی بقایا جات","Count physical cash and reconcile bank and wallet statements on one date. Blank means unknown. Enter 0 only after verifying zero. Review each reference once.","reports"],
  chakki:["Chakki policy","چکی کی ترتیب","Separate PRODUCTION from CUSTOMER_GRINDING. Reconcile flour, bran, other outputs and losses in kg. Customer wheat never enters business stock.","chakki"],
  hardware:["Hardware settings","مشینوں کی ترتیب","Check the printer, scanner, scale and drawer for this workstation. Record physical acceptance separately.","hardware"],
};
const labels = {incomplete:"Incomplete",verified:"Verified",approved:"Approved"};
const outcomes = {applied:"Catalogue imported • درآمد مکمل",already_applied:"Already imported. No changes made. / پہلے ہی درآمد ہو چکی ہے",approved:"Review approved • منظوری مکمل",verified:"Verified • تصدیق مکمل"};
const describe = name => name.replaceAll("_"," ");
const failureMessage = error => error.response?.data?.error?.message || "Could not complete the review. Check your connection and retry.";

export default function BusinessSetup() {
  const employee = useOutletContext();
  const [state,setState] = useState(null);
  const [error,setError] = useState("");
  const [key,setKey] = useState("business");
  const [busy,setBusy] = useState(false);
  const owner = employee.role === "OWNER";
  useEffect(()=>{
    if (!owner) return;
    const controller = new AbortController();
    api.get("/setup/state",{signal:controller.signal}).then(r=>setState(r.data))
      .catch(e=>{if(!controller.signal.aborted) setError(failureMessage(e));});
    return ()=>controller.abort();
  },[owner]);
  if (!owner) return <p role="alert"><T>{"Owner access required / صرف مالک کے لیے"}</T></p>;
  if (!state) return <p role="status">{error || "Loading setup…"}</p>;
  const count = Object.keys(sections).filter(k=>state.progress[k]?.status==="approved").length;
  const total = Object.keys(sections).length;
  return <div className="setup">
    <header className="su-hero">
      <div><span className="su-eyebrow">{state.branch} · <T>{state.label}</T> · <T>{state.branch==="PF"?"PILOT":"BRANCH REVIEW"}</T></span>
        <h1><T>{"Business setup "}</T><b lang="ur" dir="rtl">کاروباری سیٹ اپ</b></h1>
        <p><T>{"Owner review · Use the branch selector above to switch locations."}</T></p></div>
      <div className="su-progress"><strong>{count} / {total}</strong><T>{" reviews approved\n        "}</T><progress aria-label="Reviews approved" value={count} max={total}/></div>
    </header>
    <div className="su-tools">
      <a href="/onboarding/Business-setup.xlsx" download><FileSpreadsheet size={17}/><T>{" Excel workbook"}</T></a>
      <a href="/onboarding/owner-checklist.md" download><T>{"Owner checklist"}</T></a>
      <a href="/onboarding/migration-checklist.md" download><T>{"Migration guide"}</T></a>
    </div>
    <div className="su-layout">
      <nav aria-label="Setup reviews">{Object.entries(sections).map(([code,[name,urdu]])=>{
        const status = state.progress[code]?.status || "incomplete";
        const Icon = status==="approved"?CheckCircle2:status==="verified"?ClipboardCheck:Circle;
        return <button key={code} disabled={busy} aria-current={key===code?"step":undefined} onClick={()=>setKey(code)}>
          <Icon size={18}/><span><T>{name}</T><small lang="ur" dir="rtl">{urdu}</small></span><em className={status}><T>{labels[status]}</T></em>
        </button>;
      })}</nav>
      <Review key={key} section={key} state={state} busy={busy} setBusy={setBusy} setState={setState}/>
    </div>
  </div>;
}

function Review({section,state,busy,setBusy,setState}) {
  const [name,urdu,help,link] = sections[section];
  const fields = state.fields[section];
  const sheet = fields.length>0;
  const catalogue = section==="catalogue";
  const prior = state.progress[section] || {};
  const [text,setText] = useState("");
  const [delimiter,setDelimiter] = useState(",");
  const [headers,setHeaders] = useState([]);
  const [mapping,setMapping] = useState({});
  const [result,setResult] = useState(null);
  const [day,setDay] = useState(prior.verified_on || "");
  const [reference,setReference] = useState(prior.reference || "");
  const [confirmed,setConfirmed] = useState(false);
  const [error,setError] = useState("");
  const [index,setIndex] = useState(0);
  const approved = ["applied","already_applied","approved"].includes(result?.outcome);
  const verified = prior.status==="verified" && prior.digest===result?.digest &&
    day===prior.verified_on && reference.trim()===prior.reference;
  const reset = ()=>{setResult(null);setConfirmed(false);setIndex(0);setError("");};
  const clear = ()=>{reset();setMapping({});setHeaders([]);setText("");};
  async function call(action, file) {
    setBusy(true);setError("");
    try {
      let content=text;
      if(file) {
        clear();
        if (file.size>2000000 || !/\.(csv|tsv|txt)$/i.test(file.name)) throw new Error("Choose UTF-8 CSV, TSV or text up to 2 MB. Export the Excel sheet first.");
        content = new TextDecoder("utf-8",{fatal:true}).decode(await file.arrayBuffer());
        setText(content);
      }
      const {data}=await api.post("/setup/review",{branch:state.branch,section,action,text:content,delimiter,
        mapping:file?{}:mapping,digest:result?.digest || "",verified_on:day,reference,confirmed});
      if(action==="headers"){
        setHeaders(data.headers);
        setMapping(Object.fromEntries(fields.map(k=>[k,data.headers.find(h=>h.toLowerCase()===k)||""])));
        return;
      }
      setConfirmed(false);setIndex(0);
      setResult(action==="reopen"?null:data);
      if(action!=="preview"){
        const latest=await api.get("/setup/state");
        setState(latest.data);
      }
    } catch(e) {
      setError(e instanceof TypeError ? "Check UTF-8 encoding / فائل کی زبان چیک کریں" :
        e.isAxiosError ? failureMessage(e) : e.message);
      setConfirmed(false);
    } finally {setBusy(false);}
  }
  const bad = result?.rows.filter(r=>r.errors.length).length || 0;
  function report(){
    const info = {branch:state.branch,section,outcome:result.outcome,sha256:result.digest,backup:result.backup_id,
      records:result.rows.map(({line,errors})=>({line,errors}))};
    const url=URL.createObjectURL(new Blob([JSON.stringify(info,null,2)],{type:"application/json"}));
    const a=document.createElement("a");a.href=url;a.download=state.branch+"-"+section+"-review.json";a.click();
    setTimeout(()=>URL.revokeObjectURL(url),2000);
  }
  return <section className="su-card" aria-busy={busy}>
    <div className="su-title"><h2><T>{name}</T></h2><span lang="ur" dir="rtl">{urdu}</span></div>
    <p><T>{help}</T></p>
    <div className="su-actions">
      {link && <Link to={"/"+link}><T>{"Open "}</T>{link.replaceAll("-"," ")} <ArrowUpRight size={16}/></Link>}
      {section==="employees" && <Link to="/payroll"><T>{"Payroll "}</T><ArrowUpRight size={16}/></Link>}
      {sheet && <a href={"/onboarding/"+section+".csv"} download><Download size={16}/><T>{" Blank CSV"}</T></a>}
    </div>
    <p className="su-note"><ShieldCheck size={18}/><T>{catalogue ?
      "Approval creates products, prices and opening stock after a verified backup. Existing records cannot be overwritten." :
      "Review only. Approval records a checklist decision. It does not post balances, change settings or create accounts."}</T></p>
    {prior.verified_on && <p className="su-log">{labels[prior.status]} · {prior.verified_on} · {prior.reference} {prior.backup_id && " · Backup "+prior.backup_id}</p>}
    {prior.status==="approved" && !catalogue && <button disabled={busy} onClick={()=>call("reopen")}><T>{"Reopen review"}</T></button>}
    <fieldset disabled={busy}>
      {sheet && <>
        <h3><T>{"1. Select a file "}</T><small lang="ur" dir="rtl">فائل منتخب کریں</small></h3>
        <p><T>{"Export one branch as UTF-8 CSV. Keep barcodes as text. Maximum 250 rows. Only upload a clean copy without passwords or unrelated details."}</T></p>
        <div className="su-inputs"><label><T>{"Separator"}</T><select value={delimiter} onChange={e=>{clear();setDelimiter(e.target.value);}}>
          <option value=","><T>{"Comma"}</T></option><option value=";"><T>{"Semicolon"}</T></option><option value={"\t"}><T>{"Tab"}</T></option></select></label>
          <label><T>{"File"}</T><input key={delimiter} type="file" accept=".csv,.tsv,.txt" onChange={e=>{const f=e.target.files[0];if(f) call("headers",f);e.target.value="";}}/></label></div>
        {headers.length>0 && <details open={fields.some(f=>!mapping[f])}>
          <summary><T>{"Match columns / کالم ملائیں"}</T></summary>
          <p><T>{"Choose the corresponding heading for each field. Unmapped values stay blank. Check barcode and existing product ID carefully."}</T></p>
          <div className="su-inputs">{fields.map(field=><label key={field}>{describe(field)}
            <select value={mapping[field]||""} onChange={e=>{reset();setMapping({...mapping,[field]:e.target.value});}}>
              <option value=""><T>{"Unmapped"}</T></option>{headers.map(h=><option key={h} value={h}>{h}</option>)}
            </select></label>)}</div>
        </details>}
      </>}
      <button className="su-primary" disabled={sheet && !headers.length} onClick={()=>call("preview")}><T>{sheet?"Preview records / پیش منظر":"Start review / جائزہ شروع کریں"}</T></button>
      {result && <>
        <div className="su-title"><h3><T>{sheet? "2. Review • "+result.rows.length+" rows":"Review evidence"}</T></h3>
          {sheet && <button onClick={report}><T>{"Save report"}</T></button>}</div>
        {bad>0 && <p className="su-error" role="alert">{bad}<T>{" rows need corrections. Upload the corrected file. / غلطیاں درست کریں۔"}</T></p>}
        {result.proposal && <div className="su-note"><T>{"Proposed only · PKR · Assets "}</T>{result.proposal.assets}<T>{" · Liabilities "}</T>{result.proposal.liabilities}<T>{" · Opening debit "}</T>{result.proposal.opening_debit}<T>{" · Opening credit "}</T>{result.proposal.opening_credit}<T>{" · Debits = credits "}</T>{result.proposal.balanced_total}</div>}
        {sheet && <><div className="su-table" tabIndex="0"><table><thead><tr><th><T>{"Line"}</T></th><th><T>{"Review"}</T></th>{fields.map(f=><th key={f}>{describe(f)}</th>)}</tr></thead>
          <tbody>{result.rows.slice(index,index+10).map(r=><tr key={r.line}><td>{r.line}</td><td className={r.errors.length?"su-error":""}>{r.errors.join(" · ")||"Ready"}</td>
            {fields.map(f=><td key={f}>{r.values[f]||"—"}</td>)}</tr>)}</tbody></table></div>
          {result.rows.length>10 && <div className="su-actions"><button disabled={!index} onClick={()=>setIndex(index-10)}><T>{"Previous"}</T></button>
            {index+1}–{Math.min(index+10,result.rows.length)}<button disabled={index+10>=result.rows.length} onClick={()=>setIndex(index+10)}><T>{"Next"}</T></button></div>}</>}
        {outcomes[result.outcome] && <p className="su-success" role="status">{outcomes[result.outcome]} {result.backup_id && " · Backup "+result.backup_id}</p>}
        {result.valid && !approved && <>
          <h3><T>{verified?"Owner approval / مالک کی منظوری":"Verify evidence / تصدیق"}</T></h3>
          <div className="su-inputs"><label><T>{"Verification date"}</T><input type="date" value={day} onChange={e=>{setDay(e.target.value);setConfirmed(false);}}/></label>
            <label><T>{"Reference ID only"}</T><input maxLength={100} value={reference} placeholder="No personal or payroll details" onChange={e=>{setReference(e.target.value);setConfirmed(false);}}/></label></div>
          <label className="su-check"><input type="checkbox" checked={confirmed} onChange={e=>setConfirmed(e.target.checked)}/>
            <T>{verified && catalogue?"I approve importing all rows and posting opening stock at ":"I have checked the source evidence for "}</T>{state.branch}.</label>
          <button className="su-primary" disabled={!confirmed||!day||!reference.trim()} onClick={()=>call(verified?"approve":"verify")}>
            <T>{verified?(catalogue?"Back up and import":"Approve review"):"Mark verified"}</T></button>
        </>}
      </>}
    </fieldset>
    {busy && <p role="status"><T>{"Checking… / جانچ جاری ہے"}</T></p>}
    {error && <p className="su-error" role="alert"><T>{error}</T></p>}
    <p className="su-foot"><T>{"Keep the original file securely. Only review references and fingerprints are saved for worksheets. Reselect the same sheet to resume approval."}</T></p>
  </section>;
}
