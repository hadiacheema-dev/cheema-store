import {Link} from "react-router-dom";
import {ShoppingCart,Search,BookOpen,ReceiptText,Printer,Wallet,Wheat,Clock,Package,Users} from "lucide-react";
import {T} from "../ui/Language";
const common=[
  ["New Sale","/sales","pos",ShoppingCart],["Check Price","/items","browse",Search],
  ["Udhaar","/customers","pos",BookOpen],["Record Expense","/expenses","expense_entry",ReceiptText],
  ["Print Receipt","/receipts","pos",Printer],["Daily Closing","/closing","closing_submit",Wallet],
];
const mill=[
  ["New Grinding Order","/chakki","chakki_entry",Wheat,"new"],["Pending Orders","/chakki","chakki_entry",Clock,"pending"],
  ["Customer Collection","/chakki","chakki_entry",Package,"collect"],["Production Tasks","/chakki","chakki_entry",Wheat,"production"],
];
export default function WorkHome({employee}){
  const items=employee.role==="CHAKKI_WORKER"?mill:common;
  const manager=[["Items","/items","inventory",Package],["Purchases","/purchases","purchase_entry",Package],
    ["Attendance","/payroll","attendance",Users],["Daily Closing","/closing","closing_review",Wallet]];
  const visible=[...new Map([...items,...(employee.role==="BRANCH_MANAGER"?manager:[])].filter(([, ,grant])=>employee.permissions.includes(grant)).map(item=>[item[0]+item[1],item])).values()];
  return <section className="panel work-home"><h1><T>Daily work</T></h1>
    <div className="work-actions">{visible.map(([title,to,,Icon,task])=>
      <Link className="work-action" key={title+to} to={to} state={task?{task}:undefined}><Icon size={28} aria-hidden="true"/><T>{title}</T></Link>)}</div>
  </section>;
}
