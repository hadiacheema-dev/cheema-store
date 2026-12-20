// text-localized
import {T} from "../ui/Language";
import { Outlet, Navigate, useLocation, useNavigate } from "react-router-dom";
import Sidebar from "../components/Sidebar";
import Navbar from "../components/Navbar";
import { useEffect, useState } from "react";
import api from "../services/api";
import TrainingIndicator from "../components/TrainingIndicator";
import EmployeeLogin from "../pages/EmployeeLogin";

import {canVisit,defaultLanding} from '../routeAccess';
function ProtectedPage({employee, branchId, selectBranch, onRefresh, training}) {
  const location=useLocation();
  const [current,setCurrent]=useState(null);
  const [failed,setFailed]=useState(false);
  useEffect(()=>{
    const controller=new AbortController();
    api.get('/auth/me',{signal:controller.signal,timeout:10000})
      .then(({data})=>{if(!controller.signal.aborted){setCurrent(data);onRefresh(data);}})
      .catch(()=>{if(!controller.signal.aborted)setFailed(true);});
    return()=>controller.abort();
  },[onRefresh]);
  if(failed)return <p role="alert">Unable to check access. Please reload. / اجازت کی جانچ نہیں ہو سکی۔ دوبارہ کھولیں۔</p>;
  if(!current)return <p role="status"><T>Checking session…</T></p>;
  if(current.must_change_password || !canVisit(current,location.pathname))return <Navigate to="/" replace state={{accessDenied:true}}/>;
  return <Outlet key={branchId} context={{...employee,...current,activeBranchId:branchId,selectBranch,training}}/>;
}
export default function MainLayout() {
  const location=useLocation(), navigate=useNavigate();
  const [rememberedPortal,setRememberedPortal]=useState(()=>{try{return sessionStorage.getItem('cheema.portal')==='owner'?'owner':'staff';}catch{return 'staff';}});
  const loginPage=location.pathname==='/owner/login'||location.pathname==='/staff/login';
  const portal=location.pathname==='/owner/login'?'owner':location.pathname==='/staff/login'?'staff':rememberedPortal;
  const [training, setTraining] = useState(false);
  const [employee, setEmployee] = useState(null);
  const [ready, setReady] = useState(false);
  const [branchId, setBranchId] = useState(null);
  const [changing, setChanging] = useState(false);
  useEffect(()=>{
    let closed=[];
    const expand=()=>{
      if(closed.length)return;
      closed=[...document.querySelectorAll('.financial-document details:not([open]), .owner-dashboard details:not([open])')];
      closed.forEach(item=>{item.open=true;});
    };
    const restore=()=>{closed.forEach(item=>{if(item.isConnected)item.open=false;});closed=[];};
    window.addEventListener('beforeprint',expand);window.addEventListener('afterprint',restore);
    return()=>{window.removeEventListener('beforeprint',expand);window.removeEventListener('afterprint',restore);restore();};
  },[]);
  useEffect(()=>{
    const reveal=event=>{
      let parent=event.target.parentElement;
      while(parent){if(parent.tagName==="DETAILS")parent.open=true;parent=parent.parentElement;}
      requestAnimationFrame(()=>event.target.focus());
    };
    document.addEventListener("invalid",reveal,true);
    return()=>document.removeEventListener("invalid",reveal,true);
  },[]);
  const selectBranch = id => {
    if (id) api.defaults.headers.common["X-Branch-Id"] = String(id);
    else delete api.defaults.headers.common["X-Branch-Id"];
    setBranchId(id);
  };
  const acceptEmployee = data => {
    setEmployee(data);
    if(data){const nextPortal=data.role==='OWNER'?'owner':'staff';setRememberedPortal(nextPortal);try{sessionStorage.setItem('cheema.portal',nextPortal);}catch{/* Session routing still works without browser storage. */}}
    selectBranch(data?.branches[0]?.id ?? null);
    setChanging(false);
  };
  const signOut = async () => {
    try { await api.post("/auth/logout", null, { timeout: 10000 }); }
    catch (failure) {
      if (failure.response?.status !== 401) {
        setSessionNotice("Could not sign out. Check the local connection and try again.");
        return;
      }
    }
    const destination=employee?.role==='OWNER'?'/owner/login':'/staff/login';
    acceptEmployee(null);
    navigate(destination,{replace:true});
  };
  const [sessionNotice, setSessionNotice] = useState("");

  useEffect(() => {
    const controller = new AbortController();
    api.get("/system/mode", { signal: controller.signal, timeout: 10000 })
      .then(({ data }) => {
        if (!controller.signal.aborted) setTraining(data.demo_mode === true);
      })
      .catch(() => {
        // The active page presents any connection error.
      });
    const expire = () => {acceptEmployee(null);};
    window.addEventListener("employee-session-ended", expire);
    api.get("/auth/me", { signal: controller.signal, timeout: 10000 })
      .then(({ data }) => { if (!controller.signal.aborted) acceptEmployee(data); })
      .catch(() => {})
      .finally(() => { if (!controller.signal.aborted) setReady(true); });
    return () => { controller.abort(); window.removeEventListener("employee-session-ended", expire); };
  }, []);

  if (!ready) return <p role="status"><T>{"Checking session…"}</T></p>;
  if(!employee && !loginPage)return <Navigate to={`/${portal}/login`} replace state={{returnTo:location.pathname+location.search+location.hash,taskState:location.state}}/>;
  const differentPortal=loginPage&&employee&&((employee.role==='OWNER')!==(portal==='owner'));
  if (!employee || differentPortal || employee.must_change_password || changing) {
    return <EmployeeLogin key={portal} portal={loginPage?portal:employee?(employee.role==='OWNER'?'owner':'staff'):portal} employee={differentPortal?null:employee} training={training} onLogin={data=>{
      acceptEmployee(data);
    }} onLogout={signOut}/>;
  }
  if(loginPage){
    const intended=location.state?.returnTo;
    const safe=typeof intended==='string'&&intended.startsWith('/')&&!intended.startsWith('//')&&canVisit(employee,intended.split(/[?#]/)[0]);
    const destination=safe&&!(employee.role==='CASHIER'&&intended==='/')?intended:defaultLanding(employee);
    return <Navigate to={destination} replace state={safe?location.state?.taskState:intended?{accessDenied:true}:null}/>;
  }

  return (
    <div className="app-layout">
      <Sidebar employee={employee} />
      <div className="main-area">
        <Navbar employee={employee} branchId={branchId} onBranch={selectBranch}
          onPassword={() => setChanging(true)} onLogout={signOut} />
        <main className="page-content">
          {training && <TrainingIndicator />}
          {sessionNotice && <p className="error" role="alert">{sessionNotice}</p>}
          {location.state?.accessDenied && <p role="alert">Access denied. Please choose an authorized task. <span lang="ur" dir="rtl">رسائی کی اجازت نہیں۔ براہ کرم مجاز کام منتخب کریں۔</span></p>}
          {canVisit(employee,location.pathname) ? <ProtectedPage key={location.pathname} employee={employee} branchId={branchId} selectBranch={selectBranch} onRefresh={setEmployee} training={training}/> : <Navigate to="/" replace state={{accessDenied:true}} />}
        </main>
      </div>
    </div>
  );
}
