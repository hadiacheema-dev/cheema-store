import {ShoppingCart,TrendingUp,TrendingDown,Wallet,ReceiptText} from "lucide-react";
import {useEffect,useState} from "react";
import {Link,useOutletContext} from "react-router-dom";
import {Bar,BarChart,CartesianGrid,ResponsiveContainer,Tooltip,XAxis,YAxis} from "recharts";
import api from "../services/api";
import {T,useLanguage} from "../ui/Language";
import {BarRows,BranchChips,Card,MoneyLines} from "./simple";
import {failureText,rsPaisa,scopeParams,shopDay} from "./simpleFormat";

const periods={today:"Today",yesterday:"Yesterday",week:"Last 7 days",month:"This month"};
const compact=new Intl.NumberFormat("en-PK",{notation:"compact",maximumFractionDigits:1});
const dayLabel=value=>new Date(value+"T00:00:00Z").toLocaleDateString("en-PK",{timeZone:"UTC",day:"numeric",month:"short"});
const periodParams=period=>period==="week"?{period:"custom",start:shopDay(6),end:shopDay()}:{period};

export default function SimpleReports(){
  const {branches}=useOutletContext();
  const {t}=useLanguage();
  const [scope,setScope]=useState(branches.length>1?"all":branches[0]?.id);
  const [period,setPeriod]=useState("today");
  const [loaded,setLoaded]=useState(null);
  const [error,setError]=useState("");
  const key=`${scope}:${period}`;
  useEffect(()=>{
    const controller=new AbortController();
    api.get("/owner-dashboard",{params:{...periodParams(period),...scopeParams(scope)},signal:controller.signal,timeout:30000})
      .then(({data})=>{if(!controller.signal.aborted){setLoaded({key:`${scope}:${period}`,data});setError("");}})
      .catch(failure=>{if(!controller.signal.aborted)setError(failureText(failure));});
    return()=>controller.abort();
  },[scope,period]);
  const data=loaded?.key===key?loaded.data:null, sum=data?.summary;
  const days=data?.trend.daily.map(row=>({day:dayLabel(row.date),paisa:row.recognized_revenue,sales:Number(row.recognized_revenue)/100}))??[];
  const best=data?[...data.products].sort((a,b)=>Number(b.revenue)-Number(a.revenue)).slice(0,8):[];
  const loss=Number(sum?.net_profit)<0;
  return <section className="simple-page">
    <header className="simple-heading"><h1><T>Reports</T></h1>
      {data&&<small>{data.start===data.end?dayLabel(data.start):`${dayLabel(data.start)} – ${dayLabel(data.end)}`}</small>}</header>
    <div className="chips" role="group" aria-label="Period">{Object.entries(periods).map(([value,label])=>
      <button type="button" key={value} aria-pressed={period===value} onClick={()=>setPeriod(value)}><T>{label}</T></button>)}</div>
    <BranchChips branches={branches} value={scope} onChange={setScope}/>
    {error&&<p className="error" role="alert"><T>{error}</T></p>}
    {!data&&!error&&<p role="status"><T>Loading…</T></p>}
    {data&&<>
      <div className="simple-cards">
        <Card big icon={ShoppingCart} tone="sale" label="Sales" value={rsPaisa(sum.recognized_revenue)}/>
        <Card icon={TrendingUp} tone="profit" label="Profit" value={rsPaisa(sum.gross_profit)} note={<T>before expenses</T>} bad={Number(sum.gross_profit)<0}/>
        <Card icon={Wallet} tone="expense" label="Expenses" value={rsPaisa(sum.operating_expenses)}/>
        <Card icon={loss?TrendingDown:TrendingUp} tone={loss?"expense":"profit"} label={loss?"Loss after expenses":"Profit after expenses"} value={rsPaisa(sum.net_profit)} bad={loss}/>
        <Card icon={ReceiptText} tone="bill" label="Bills" value={data.bills??"—"} note={data.bills>0&&<><T>Average bill</T> {rsPaisa(Number(sum.recognized_revenue)/data.bills)}</>}/>
      </div>
      {days.length>1&&<section className="simple-panel"><h2><T>Sales each day</T></h2>
        <div className="simple-chart"><ResponsiveContainer width="100%" height={240}>
          <BarChart data={days} accessibilityLayer margin={{top:8,right:4,left:0,bottom:0}}>
            <CartesianGrid vertical={false} stroke="#e3e9ef"/>
            <XAxis dataKey="day" tick={{fontSize:13,fill:"#4b5c6b"}} tickLine={false} minTickGap={18}/>
            <YAxis width={48} tick={{fontSize:13,fill:"#4b5c6b"}} tickLine={false} axisLine={false} tickFormatter={value=>compact.format(value)}/>
            <Tooltip cursor={{fill:"#eef4fa"}} formatter={(_value,_name,item)=>[rsPaisa(item.payload.paisa),t("Sales")]}/>
            <Bar dataKey="sales" fill="#2478bd" radius={[4,4,0,0]} maxBarSize={34} isAnimationActive={false}/>
          </BarChart></ResponsiveContainer></div></section>}
      <section className="simple-panel"><h2><T>Where the money goes</T></h2>
        <MoneyLines rows={[["Sales",sum.recognized_revenue],["Cost of goods sold",-Number(sum.cogs)],["Profit before expenses",sum.gross_profit,true],
          ["Shop expenses and salaries",-Number(sum.operating_expenses)],[loss?"Loss after expenses":"Profit after expenses",sum.net_profit,true]]}/></section>
      {best.length>0&&<section className="simple-panel"><h2><T>Best-selling items</T></h2>
        <BarRows rows={best.map(row=>({name:row.product,value:row.revenue}))}/></section>}
      {data.branch_rows.length>1&&<section className="simple-panel"><h2><T>Sales by branch</T></h2>
        <BarRows rows={data.branch_rows.map(row=>({name:row.name,value:row.recognized_revenue}))}/></section>}
      <section className="simple-panel"><h2>{data.end===shopDay()?<T>Money now</T>:<><T>Money on</T> {dayLabel(data.end)}</>}</h2>
        <MoneyLines rows={[["Cash",sum.cash],["JazzCash",sum.jazzcash],["EasyPaisa",sum.easypaisa],["Bank",sum.bank],
          ["Udhaar to collect",sum.receivables],["To pay suppliers",sum.supplier_liabilities]]}/></section>
    </>}
    <Link className="simple-more" to="/report-center"><T>Detailed reports</T></Link>
  </section>;
}
