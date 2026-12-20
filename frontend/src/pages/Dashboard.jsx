import {lazy,Suspense} from "react";
import {useOutletContext} from "react-router-dom";
import {T} from "../ui/Language";
import WorkHome from "./WorkHome";

const Home=lazy(()=>import("./Home"));
export default function Dashboard(){
  const employee=useOutletContext();
  return employee.role==="OWNER"?<Suspense fallback={<p role="status"><T>Loading…</T></p>}><Home/></Suspense>:<WorkHome employee={employee}/>;
}
