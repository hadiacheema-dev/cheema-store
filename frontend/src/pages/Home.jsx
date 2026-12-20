import {useEffect,useState} from "react";
import {Link,useNavigate,useOutletContext} from "react-router-dom";
import {Banknote,BookOpen,ChevronRight,PackagePlus,ReceiptText,ShoppingCart,Tag,TrendingUp,UserPlus,Wallet} from "lucide-react";
import api from "../services/api";
import {T} from "../ui/Language";
import {BranchChips,Card} from "./simple";
import {failureText,rs,rsPaisa,scopeParams} from "./simpleFormat";

const methods={CASH:"Cash",JAZZCASH:"JazzCash",EASYPAISA:"EasyPaisa",BANK_TRANSFER:"Bank transfer",SPLIT:"Split Payment",UDHAAR:"Udhaar"};
const clock=new Intl.DateTimeFormat("en-PK",{timeZone:"Asia/Karachi",day:"numeric",month:"short",hour:"numeric",minute:"2-digit"});
// Only the things an owner acts on. Everything else stays in Detailed reports.
const attention=[
  ["Out of stock","items out of stock","/items?show=low"],
  ["Low stock","items running low","/items?show=low"],
  ["Digital customer payments to review","online payments to check","/payments"],
  ["Overdue customer balance","Udhaar is overdue","/customers"],
  ["Expenses awaiting approval","expenses to approve","/expenses"],
  ["Payroll runs awaiting approval","salaries to approve","/payroll"],
  ["Transfers awaiting receipt","branch transfers on the way","/branch-transfers"],
];

function attentionRows(data,sample){
  const rows=attention.flatMap(([metric,label,to])=>{
    const found=data.operations.filter(row=>row.section==="Attention"&&row.metric===metric&&Number(row.value)>0);
    if(!found.length)return [];
    const total=found.reduce((sum,row)=>sum+Number(row.value),0);
    return [{label,to,amount:found[0].unit==="paisa"?rsPaisa(total):total,branches:found.map(row=>row.branch)}];
  });
  if(!sample&&data.operations.some(row=>row.branch==="System"))rows.push({label:"Backup needs checking",to:"/backup-recovery",amount:"",branches:[]});
  return rows;
}

export default function Home(){
  const owner=useOutletContext(), navigate=useNavigate();
  const {branches}=owner;
  const branchKey=branches.map(branch=>branch.id).join(",");
  const [scope,setScope]=useState(branches.length>1?"all":branches[0]?.id);
  const [loaded,setLoaded]=useState(null);
  const [error,setError]=useState("");
  const [messages,setMessages]=useState([]);

  useEffect(()=>{
    const controller=new AbortController(), options={signal:controller.signal,timeout:30000};
    const ids=branchKey.split(",").map(Number).filter(id=>scope==="all"||id===scope);
    const load=()=>Promise.all([
      api.get("/owner-dashboard",{...options,params:{period:"today",...scopeParams(scope)}}),
      ...ids.map(id=>api.get("/pos/sales",{...options,params:{branch_id:id}})),
    ]).then(([report,...lists])=>{
      if(controller.signal.aborted)return;
      const sales=lists.flatMap(list=>list.data.sales).sort((a,b)=>b.created_at.localeCompare(a.created_at)).slice(0,8);
      setLoaded({scope,data:report.data,sales,at:new Date()});setError("");
    }).catch(failure=>{if(!controller.signal.aborted)setError(failureText(failure));});
    const read=()=>api.get("/voice/messages",options).then(({data})=>{if(!controller.signal.aborted)setMessages(data);}).catch(()=>{/* Sales figures stay useful without messages. */});
    load();read();
    const timer=setInterval(()=>{load();read();},60000);
    return()=>{clearInterval(timer);controller.abort();};
  },[scope,branchKey]);

  const current=loaded?.scope===scope?loaded:null;
  const data=current?.data, today=data?.summary, before=data?.previous.summary;
  const alerts=data?attentionRows(data,owner.training):[];
  function finish(id){
    api.post(`/voice/messages/${id}/done`,null,{timeout:10000}).then(()=>setMessages(list=>list.filter(item=>item.id!==id))).catch(failure=>setError(failureText(failure)));
  }
  function open(row){
    const branch=branches.find(item=>item.name===row.branches[0]);
    if(branch)owner.selectBranch(branch.id);
    navigate(row.to);
  }
  return <section className="simple-page">
    <header className="simple-heading"><h1><T>Today</T></h1>
      {current&&<small><T>Updated</T> {clock.format(current.at)}</small>}</header>
    <BranchChips branches={branches} value={scope} onChange={setScope}/>
    {error&&<p className="error" role="alert"><T>{error}</T></p>}
    {!data&&!error&&<p role="status"><T>Loading…</T></p>}
    {data&&<div className="simple-cards">
      <Card big icon={ShoppingCart} tone="sale" label="Sales" value={rsPaisa(today.recognized_revenue)} note={<><T>Yesterday</T> {rsPaisa(before?.recognized_revenue??0)}</>}/>
      <Card icon={TrendingUp} tone="profit" label="Profit" value={rsPaisa(today.gross_profit)} note={<T>before expenses</T>} bad={Number(today.gross_profit)<0}/>
      <Card icon={Wallet} tone="expense" label="Expenses" value={rsPaisa(today.operating_expenses)}/>
      <Card icon={ReceiptText} tone="bill" label="Bills" value={data.bills??"—"}/>
      <Card icon={BookOpen} tone="udhaar" label="Udhaar to collect" value={rsPaisa(today.receivables)}/>
    </div>}
    <div className="quick-actions">
      <Link className="tone-sale" to="/sales"><ShoppingCart/><T>New Sale</T></Link>
      <Link className="tone-bill" to="/items" state={{hint:"Tap an item, then press Add stock."}}><PackagePlus/><T>Add stock</T></Link>
      <Link className="tone-udhaar" to="/items" state={{hint:"Tap an item, then press Change price."}}><Tag/><T>Change a price</T></Link>
      <Link className="tone-staff" to="/employees" state={{add:true}}><UserPlus/><T>Add staff</T></Link>
    </div>
    {messages.length>0&&<section className="simple-panel"><h2><T>Messages from staff</T></h2>
      <ul className="simple-list">{messages.map(item=><li key={item.id}><div>
        <span><b dir="auto">{item.message}</b><small>{item.from} · {item.branch} · {clock.format(new Date(item.created_at))}</small></span>
        <button type="button" className="message-done" onClick={()=>finish(item.id)}><T>Done</T></button></div></li>)}</ul>
    </section>}
    {alerts.length>0&&<section className="simple-panel"><h2><T>Needs attention</T></h2>
      <ul className="simple-list">{alerts.map(row=><li key={row.label}><button type="button" onClick={()=>open(row)}>
        <span><b>{row.amount} <T>{row.label}</T></b>{scope==="all"&&row.branches.length>0&&<small>{row.branches.join(" · ")}</small>}</span><ChevronRight/></button></li>)}</ul>
    </section>}
    {current&&<section className="simple-panel"><h2><T>Latest sales</T></h2>
      {current.sales.length?<ul className="simple-list">{current.sales.map(sale=><li key={sale.id}><div>
        <Banknote className="simple-icon"/><span><b>{rs(sale.total)}</b><small>{sale.branch_name} · {sale.cashier_name} · {clock.format(new Date(sale.created_at))}</small></span>
        <em><T>{methods[sale.payment_method]||sale.payment_method}</T></em></div></li>)}</ul>:<p><T>No sales yet.</T></p>}
    </section>}
  </section>;
}
