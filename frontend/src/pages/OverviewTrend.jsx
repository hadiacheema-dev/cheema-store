import {useEffect,useState} from "react";
import {Bar,BarChart,CartesianGrid,Legend,ResponsiveContainer,Tooltip,XAxis,YAxis} from "recharts";
import api from "../services/api";
import {T,useLanguage} from "../ui/Language";

// Date grouping only. Every sales, expense and profit value comes directly
// from the existing authorized financial report endpoint.
export default function OverviewTrend({data,money}){
  const [rows,setRows]=useState(null),[error,setError]=useState(false);
  const {t}=useLanguage();
  useEffect(()=>{
    const controller=new AbortController();
    setRows(null);setError(false);
    const start=new Date(data.start+"T00:00:00Z"),end=new Date(data.end+"T00:00:00Z");
    const days=Math.round((end-start)/86400000)+1;
    const buckets=[];
    for(let d=new Date(start);d<=end;){
      const next=new Date(d);
      if(days>84)next.setUTCMonth(next.getUTCMonth()+1,1);
      else next.setUTCDate(next.getUTCDate()+(days>14?7:1));
      const through=new Date(Math.min(end,new Date(next-86400000)));
      buckets.push([d.toISOString().slice(0,10),through.toISOString().slice(0,10)]);
      d=next;
    }
    async function load(){
      const result=[];
      for(let i=0;i<buckets.length;i+=3){
        const chunk=await Promise.all(buckets.slice(i,i+3).map(async([start,end])=>{
          const {data:report}=await api.get("/financial-reports/profit-loss",{signal:controller.signal,timeout:30000,
            params:{period:"custom",start,end,...(data.branches.length>1?{consolidated:true}:{branch_id:data.branches[0].id})}});
          return {date:start,exact:{sales:report.summary.recognized_revenue,expenses:report.summary.operating_expenses,profit:report.summary.net_profit},sales:report.summary.recognized_revenue==null?null:Number(report.summary.recognized_revenue)/100,
            expenses:report.summary.operating_expenses==null?null:Number(report.summary.operating_expenses)/100,
            profit:report.summary.net_profit==null?null:Number(report.summary.net_profit)/100};
        }));
        result.push(...chunk);
      }
      if(!controller.signal.aborted)setRows(result);
    }
    load().catch(()=>{if(!controller.signal.aborted)setError(true);});
    return()=>controller.abort();
  },[data]);
  return <section className="panel owner-section overview-trend"><h2><T>Sales, expenses and profit</T></h2>
    {error?<p role="status"><T>Graph unavailable. Open Financial reports for the figures.</T></p>:!rows?<p role="status"><T>Loading chart…</T></p>:
      <><div className="owner-chart" style={{height:230}}><ResponsiveContainer width="100%" height="100%">
        <BarChart data={rows}><CartesianGrid strokeDasharray="3 3" vertical={false}/><XAxis dataKey="date" tick={{fontSize:11}}/>
          <YAxis tickFormatter={n=>new Intl.NumberFormat("en-PK",{notation:"compact"}).format(n)} width={55}/>
          <Tooltip formatter={(_v,name,item)=>[t(money(item.payload.exact[item.dataKey])),name]}/><Legend/>
          <Bar dataKey="sales" name={t("Total sales")} fill="#193d5b"/><Bar dataKey="expenses" name={t("Business expenses")} fill="#ba7a21"/>
          <Bar dataKey="profit" name={t("Net profit or loss")} fill="#138568"/>
        </BarChart>
      </ResponsiveContainer></div>
      <details><summary><T>View trend data</T></summary><div className="purchase-table"><table>
        <thead><tr><th><T>From</T></th><th><T>Total sales</T></th><th><T>Business expenses</T></th><th><T>Net profit or loss</T></th></tr></thead>
        <tbody>{rows.map(r=><tr key={r.date}><td>{r.date}</td>{["sales","expenses","profit"].map(k=><td key={k}><T>{money(r.exact[k])}</T></td>)}</tr>)}</tbody>
      </table></div></details></>}
  </section>;
}
