// text-localized
import {T} from "../ui/Language";
import { useState } from "react";
import { useNavigate, useOutletContext } from "react-router-dom";
import { ArrowUpRight, PackageOpen, PackageMinus, Truck, BookOpenCheck, Wallet, TriangleAlert } from "lucide-react";
import { attentionValues } from "./attentionModel";

const cards = [
  ["out","Out of stock","اسٹاک ختم",PackageOpen,"critical","/inventory","browse"],
  ["low","Low stock","کم اسٹاک",PackageMinus,"warning","/inventory","browse"],
  ["pending","Pending transfers","زیر التوا منتقلی",Truck,"warning","/branch-transfers","transfer_dispatch","transfer_receive"],
  ["overdue","Overdue Udhaar","واجب الادا ادھار",BookOpenCheck,"critical","/customers","credit_manage"],
  ["payments","Verify digital payments","ڈیجیٹل ادائیگی کی تصدیق",Wallet,"warning","/payments","verify_payments"],
  ["issues","Transfer issues","منتقلی کے مسائل",TriangleAlert,"critical","/branch-transfers","transfer_dispatch","transfer_receive"],
];

export default function AttentionCenter({ data, today, money, children }) {
  const { permissions, branches, selectBranch } = useOutletContext();
  const navigate = useNavigate();
  const [expanded,setExpanded] = useState(null);
  const historical = data.end !== today;

  function open(branch, path, attention) {
    const target = branches.find(b => b.id === branch.id);
    if (!target) return;
    selectBranch(target.id);
    navigate(path, { state:{attention, end:data.end, branchCode:target.branch_code} });
  }

  return <section className="panel owner-section attention-center" aria-labelledby="attention-heading">
    <h2 id="attention-heading"><T>{"Owner Attention Center "}</T><small><T>{"as of "}</T>{data.end}</small></h2>
    <div className="attention-grid">
      {cards.map(([key,label,urdu,Icon,severity,path,...grants]) => {
        const {total,split,missing,active,branches:rows} = attentionValues(data,key,today);
        const canOpen = !missing && grants.some(grant => permissions.includes(grant));
        const choose = rows.length > 1 || (historical && key !== "overdue");
        const show = expanded === key;
        const format = value => value == null ? "Unavailable" :
          key === "overdue" ? money(value) : value.toLocaleString("en-PK");
        const note = key === "pending" ? "Approval / receipt" : key === "issues" ? "Disputed" : "";
        const extra = key === "pending" ? "Stock pending" : "Overdue";
        const flagOnly = total === 0n && rows[0]?.flag > 0n;
        const Tag = canOpen ? "button" : "div";
        return <div className="attention-item" key={key}>
          <Tag className={`attention-card ${active ? severity : missing ? "unavailable" : "clear"}`}
            {...(canOpen && {type:"button",onClick:() => choose ? setExpanded(show ? null : key) : open(rows[0].branch,path,key),
              ...(choose && {"aria-expanded":show,"aria-controls":"review-"+key})})}>
            <span className="attention-icon"><Icon size={21} aria-hidden="true" /></span>
            <span className="attention-body">
              <span className="attention-title"><T>{label}</T></span>
              <span lang="ur" dir="rtl">{urdu}</span>
              {split ? <span className="attention-split">{rows.map(({branch,value,flag}) =>
                <span key={branch.id}>{branch.branch_code} <b>{format(value)}</b>{flag > 0n && <small> {extra} {format(flag)}</small>}</span>)}</span>
                : <strong className={missing ? "attention-missing" : ""}>{format(flagOnly ? rows[0].flag : total)}</strong>}
              {note && <small>{flagOnly ? extra : note}{!flagOnly && !split && rows[0]?.flag > 0n && ` · ${extra} ${format(rows[0].flag)}`}</small>}
              {missing && historical && ["low","out"].includes(key) && <small><T>{"Current stock only"}</T></small>}
            </span>
            {canOpen && <ArrowUpRight className="attention-arrow" size={16} aria-hidden="true" />}
          </Tag>
          {choose && canOpen && <div id={"review-"+key} hidden={!show} className="attention-options">
            {historical && key !== "overdue" && <small><T>{"Open current queue"}</T></small>}
            {rows.map(({branch,value,flag}) => <button type="button" key={branch.id} onClick={() => open(branch,path,key)}>
              {branch.name} · {note} {format(value)}{flag > 0n && ` · ${extra} ${format(flag)}`}
            </button>)}
          </div>}
        </div>;
      })}
    </div>
    <details>
      <summary><T>{"View detailed information"}</T></summary>
      <p className="owner-note"><T>{"Pending includes approval, receipt and partial receipt. Stock pending and overdue counts may overlap other statuses. Transfers appear at both participating branches."}</T></p>
      {children}
      {permissions.some(p => ["transfer_dispatch","transfer_receive"].includes(p)) &&
        <button type="button" className="secondary-btn" onClick={() => data.branches.length === 1 ?
          open(data.branches[0],"/branch-transfers","all") : navigate("/branch-transfers")}><T>{"Review branch transfers / برانچ منتقلی"}</T></button>}
    </details>
  </section>;
}
