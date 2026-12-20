import {T} from "../ui/Language";
import {rsPaisa} from "./simpleFormat";

export function BranchChips({branches,value,onChange}){
  if(branches.length<2)return null;
  return <div className="chips" role="group" aria-label="Branch">
    {[{id:"all",name:"All branches"},...branches].map(branch=><button type="button" key={branch.id} aria-pressed={value===branch.id}
      onClick={()=>onChange(branch.id)}><T>{branch.name}</T></button>)}
  </div>;
}
// The icon and its colour say what a number is before the words are read.
export function Card({label,value,note,big,bad,icon:Icon,tone}){
  return <div className={`simple-card${big?" simple-card--big":""}${bad?" simple-card--bad":""}`}>
    {Icon&&<i className={`tone tone-${tone}`} aria-hidden="true"><Icon/></i>}
    <span><T>{label}</T></span><strong>{value}</strong>{note&&<small>{note}</small>}
  </div>;
}
export function BarRows({rows}){
  const most=Math.max(1,...rows.map(row=>Number(row.value)));
  return <ul className="bar-rows">{rows.map(row=><li key={row.name}><div><span>{row.name}</span><b>{rsPaisa(row.value)}</b></div>
    <i aria-hidden="true"><i style={{width:`${Math.max(0,Number(row.value))/most*100}%`}}/></i></li>)}</ul>;
}
export function MoneyLines({rows}){
  return <dl className="money-lines">{rows.map(([label,value,strong])=><div key={label} className={strong?"strong":undefined}>
    <dt><T>{label}</T></dt><dd>{rsPaisa(value)}</dd></div>)}</dl>;
}
