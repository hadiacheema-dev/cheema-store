import {Link,useOutletContext} from "react-router-dom";
import {ShoppingCart,TrendingUp,ReceiptText,Package,Users,BookOpen,Truck,ChartNoAxesCombined} from "lucide-react";
import {T} from "../ui/Language";
export default function ReportCenter(){
  const employee=useOutletContext();
  const permitted=grant=>employee.permissions.includes(grant);
  const items=[
    ["Daily sales","/financial-reports?report=overview&period=daily","financial_reports",ShoppingCart],
    ["Profit and loss","/financial-reports?report=profit-loss&period=monthly","financial_reports",TrendingUp],
    ["Expenses","/expenses","expense_review",ReceiptText],["Stock","/financial-reports?report=inventory","financial_reports",Package],
    ["Employee salaries","/payroll","payroll",Users],["Customer Udhaar","/customers","credit_manage",BookOpen],
    ["Supplier balances","/financial-reports?report=supplier-payables","financial_reports",Truck],
    ["Branch performance","/owner-overview?report=branches","financial_reports",ChartNoAxesCombined],
  ];
  return <section className="panel"><h1><T>Reports</T></h1><div className="work-actions">
    {items.filter(([, ,grant])=>permitted(grant)).map(([title,to,,Icon])=><Link key={title}
      to={title==="Branch performance"&&employee.role!=="OWNER"?"/financial-reports?report=overview&branch=all":to}
      state={title==="Branch performance"&&employee.role==="OWNER"?{ownerFilters:{period:"month",branch:"all",start:"",end:""}}:undefined} className="work-action">
      <Icon size={24} aria-hidden="true"/><T>{title}</T>
    </Link>)}
  </div>
    <details><summary><T>Advanced reports</T></summary>
      {permitted("accounting")&&<Link className="secondary-btn" to="/reports"><T>Accounting</T></Link>}
      {permitted("financial_reports")&&["trial-balance","ledger","reconciliation","balance-sheet"].map(report=>
        <Link className="secondary-btn" key={report} to={"/financial-reports?report="+report}><T>{{
          "trial-balance":"Trial Balance",ledger:"General Ledger",reconciliation:"Financial Reconciliation","balance-sheet":"Balance Sheet",
        }[report]}</T></Link>)}
    </details>
  </section>;
}
