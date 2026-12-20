import {Banknote,Wallet,Landmark,TrendingUp,ReceiptText,HandCoins,Users,ShoppingBag} from "lucide-react";
import {T,translate,useLanguage} from "../ui/Language";

const primary=[["recognized_revenue","Total sales",ShoppingBag],["gross_profit","Gross profit",TrendingUp],
  ["operating_expenses","Business expenses",ReceiptText],["net_profit","Net profit or loss",TrendingUp]];
const funds=[["cash","Recorded cash",Banknote],["jazzcash","JazzCash",Wallet],["easypaisa","EasyPaisa",Wallet],["bank","Bank",Landmark],
  ["receivables","Money to receive",HandCoins],["supplier_liabilities","Money to pay",HandCoins],["outstanding_salaries","Unpaid salaries",Users]];
export default function OwnerOverview({summary,money}){
  const {language}=useLanguage();
  const cards=items=>items.map(([key,label,Icon])=><div key={key} className={summary[key]!=null&&BigInt(summary[key])<0n?"overview-number negative":"overview-number"}>
    <dt><Icon size={18} aria-hidden="true"/><T>{label}</T></dt>
    <dd>{money(summary[key])}</dd>
    {language==="en"&&<small lang="ur" dir="rtl">{translate(label,"ur")}</small>}
  </div>);
  return <section className="owner-overview" aria-label="Business overview">
    <dl className="overview-primary">{cards(primary)}</dl>
    <dl className="overview-balances">{cards(funds)}</dl>
    <p className="owner-note"><T>Stock and account balances are recorded amounts. Count cash and check statements separately.</T></p>
  </section>;
}
