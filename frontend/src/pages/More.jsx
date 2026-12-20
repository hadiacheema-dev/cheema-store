import {Link,useOutletContext} from "react-router-dom";
import {ChevronRight} from "lucide-react";
import {T} from "../ui/Language";
import {menuFor} from "../navigation";
import {canVisit} from "../routeAccess";

export default function More(){
  const {groups}=menuFor(useOutletContext(),canVisit);
  return <section className="simple-page"><header className="simple-heading"><h1><T>More</T></h1></header>
    {groups.map(([title,items])=><section key={title} className={`simple-panel${items.every(([,,shown])=>shown)?" phone-only":""}`}><h2><T>{title}</T></h2>
      <ul className="simple-list">{items.map(([name,path,shown])=><li key={path} className={shown?"phone-only":undefined}>
        <Link to={path}><span><b><T>{name}</T></b></span><ChevronRight/></Link></li>)}</ul></section>)}
  </section>;
}
