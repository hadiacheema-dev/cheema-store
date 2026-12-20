import {NavLink} from "react-router-dom";
import {BookOpen,ChartNoAxesCombined,Home,Menu,Printer,ReceiptText,ShoppingCart,Store,Tag,Users,Wallet,Wheat} from "lucide-react";
import {business} from "../business";
import {menuFor} from "../navigation";
import {canVisit} from "../routeAccess";
import {T,translate,useLanguage} from "../ui/Language";

const icons={"/":Home,"/sales":ShoppingCart,"/items":Tag,"/summary":ChartNoAxesCombined,"/customers":BookOpen,"/expenses":ReceiptText,
  "/employees":Users,"/receipts":Printer,"/closing":Wallet,"/chakki":Wheat,"/more":Menu};
export default function Sidebar({employee}){
  const {language}=useLanguage();
  const {main,phone,more,extra}=menuFor(employee,canVisit);
  const items=more?[...main,["More","/more"]]:main;
  const place=path=>path==="/more"?(extra?"":" phone-only"):phone.includes(path)?"":" computer-only";
  return <aside className="sidebar">
    <div className="brand"><Store size={28}/><div><h2>{business.name}</h2><small lang="ur" dir="rtl">{business.nameUrdu}</small></div></div>
    <nav aria-label="Main navigation">{items.map(([name,path])=>{
      const Icon=icons[path];
      return <NavLink key={path} to={path} end={path==="/"} className={({isActive})=>`nav-link${isActive?" active":""}${place(path)}`}>
        <Icon size={24} aria-hidden="true"/><span><T>{name}</T>{language==="en"&&<small lang="ur" dir="rtl">{translate(name,"ur")}</small>}</span></NavLink>;})}</nav>
  </aside>;
}
