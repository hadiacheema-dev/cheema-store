import {useLocation} from "react-router-dom";
import {UserCircle} from "lucide-react";
import {business} from "../business";
import {LanguageSelect,T} from "../ui/Language";
import VoiceHelper from "../voice/VoiceHelper";

// Home and Reports carry their own "All branches" choice.
const ownBranchChoice=["/","/summary","/more","/employees"];
export default function Navbar({employee,branchId,onBranch,onPassword,onLogout}){
  const {pathname}=useLocation();
  const chooseBranch=employee.branches.length>1&&!(employee.role==="OWNER"&&ownBranchChoice.includes(pathname));
  return <header className="navbar">
    <strong className="navbar-business">{employee.branches.length===1?employee.branches[0].name:business.name}</strong>
    <div className="navbar-right">
      {chooseBranch&&<label><span><T>Branch</T></span><select value={branchId??""} onChange={event=>onBranch(Number(event.target.value))}>
        {employee.branches.map(branch=><option key={branch.id} value={branch.id}>{branch.name}</option>)}</select></label>}
      <VoiceHelper key={branchId} employee={employee}/>
      <LanguageSelect/>
      <details className="account-menu"><summary><UserCircle size={24}/><span>{employee.full_name}<small className="account-role"><T>{employee.role==="OWNER"?"Owner":"Staff"}</T></small></span></summary>
        <div><button type="button" onClick={onPassword}><T>Change password</T></button><button type="button" onClick={onLogout}><T>Sign out</T></button></div></details>
    </div>
  </header>;
}
