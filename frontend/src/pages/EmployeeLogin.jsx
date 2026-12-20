// text-localized
import {T} from "../ui/Language";
import TrainingIndicator from "../components/TrainingIndicator";
import {Link,useLocation,useNavigate} from "react-router-dom";
import "./PortalLogin.css";
import { useEffect, useState } from "react";
import { business } from "../business";
import api from "../services/api";
import {LanguageSelect} from "../ui/Language";

export default function EmployeeLogin({ employee, training, onLogin, onLogout, portal = "staff" }) {
  const location=useLocation();
  const navigate=useNavigate();
  const [fields, setFields] = useState({ username: "", password: "", current_password: "" });
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);
  const changing = Boolean(employee);
  // Only the public demo website answers this. Everywhere else people sign in with a password.
  const [visitor, setVisitor] = useState(false);
  useEffect(() => {
    const controller = new AbortController();
    api.get("/demo/info", { signal: controller.signal, timeout: 20000 }).then(({ data }) => setVisitor(data?.online_demo === true)).catch(() => {});
    return () => controller.abort();
  }, []);
  async function tryAs(who) {
    if (busy) return;
    setBusy(true);
    setError("");
    try {
      const { data } = await api.post(`/demo/login/${who}`, null, { timeout: 30000 });
      navigate(`/${who}/login`, { replace: true });
      onLogin(data);
    }
    catch (failure) { setError(failure.response?.data?.error?.message || "Cannot connect to the local store system."); }
    finally { setBusy(false); }
  }
  const change = event => setFields(previous => ({ ...previous, [event.target.name]: event.target.value }));

  async function submit(event) {
    event.preventDefault();
    if (busy) return;
    setBusy(true);
    setError("");
    try {
      if (changing) {
        await api.post("/auth/password", { current_password: fields.current_password, password: fields.password });
        onLogout();
        setFields({ username: "", password: "", current_password: "" });
        setError("Password changed. Sign in with the new password.");
      } else {
        const { data } = await api.post(`/auth/${portal}/login`, { username: fields.username, password: fields.password });
        setFields({ username: "", password: "", current_password: "" });
        onLogin(data);
      }
    } catch (failure) {
      setError(failure.response?.data?.error?.message || "Cannot connect to the local store system.");
    } finally {
      setBusy(false);
    }
  }

  if (visitor && !changing) return (
    <main className={`employee-login portal-login portal-${portal}`}>
      <div className="panel employee-form">
        <LanguageSelect/>
        <TrainingIndicator/>
        <h1>{business.name}</h1>
        <p lang="ur" dir="rtl" className="business-urdu">{business.nameUrdu}</p>
        <p><T>This is a demo. Try anything: the sample records reset every day.</T></p>
        {error && <p className="error" role="alert"><T>{error}</T></p>}
        <div className="demo-choices">
          <button type="button" className="primary-btn" disabled={busy} onClick={() => tryAs("owner")}><T>Try as owner</T><small><T>Sales, profit, stock and reports</T></small></button>
          <button type="button" className="primary-btn demo-staff" disabled={busy} onClick={() => tryAs("staff")}><T>Try as staff</T><small><T>Make a sale and print a receipt</T></small></button>
        </div>
        <p><small><T>Other visitors can see what you type, so please do not enter real names or phone numbers.</T></small></p>
      </div>
    </main>
  );
  return (
    <main className={`employee-login portal-login portal-${portal}`}>
      <form className="panel employee-form" onSubmit={submit}>
        <LanguageSelect/>
        {training && <TrainingIndicator />}
        <h1>{business.name}</h1>
        <p lang="ur" dir="rtl" className="business-urdu">{business.nameUrdu}</p>
        {changing ? <h2><T>Change password</T></h2> : <nav className="portal-choice" aria-label="Who is signing in?">
          {[["owner","Owner","مالک"],["staff","Staff","ملازم"]].map(([key,en,ur]) => <Link key={key} to={`/${key}/login`} replace state={location.state}
            aria-current={portal===key ? "page" : undefined}>{en}<small lang="ur" dir="rtl">{ur}</small></Link>)}
        </nav>}
        {error && <p className="error" role="alert"><T>{error}</T></p>}
        <fieldset disabled={busy} className="inv-form-grid">
          {changing ? <label><T>{"Current password"}</T><input type="password" autoComplete="current-password" name="current_password" value={fields.current_password} onChange={change} required /></label>
            : <label><T>{"Username "}</T><small lang="ur" dir="rtl">صارف کا نام</small><input name="username" autoComplete="username" value={fields.username} onChange={change} required /></label>}
          <label><T>{changing ? "New password" : "Password"}</T> <small lang="ur" dir="rtl">پاس ورڈ</small>
            <input type="password" name="password" autoComplete={changing ? "new-password" : "current-password"}
              minLength={changing ? 5 : undefined} maxLength={128} value={fields.password} onChange={change} required />
          </label>
        </fieldset>
        <div className="employee-actions">
          <button className="primary-btn" disabled={busy}><T>{busy ? "Please wait…" : changing ? "Change password" : "Sign in"}</T></button>
          {changing && <button type="button" className="secondary-btn" onClick={onLogout}><T>{"Sign out"}</T></button>}
        </div>
      </form>
    </main>
  );
}
