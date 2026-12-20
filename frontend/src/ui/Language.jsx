import {createContext,useContext,useEffect,useState} from "react";
import {translate} from "./translation";
export {translate} from "./translation";

const LanguageContext=createContext({language:"en",setLanguage:()=>{}});
export function LanguageProvider({children}) {
  const [language,setLanguage]=useState(()=>{
    try {return localStorage.getItem("cheema.language")==="ur"?"ur":"en";}
    catch{return "en";}
  });
  useEffect(()=>{
    document.documentElement.lang=language;
    document.documentElement.dir=language==="ur"?"rtl":"ltr";
    try {localStorage.setItem("cheema.language",language);}catch{/* Storage can be disabled. */}
  },[language]);
  return <LanguageContext.Provider value={{language,setLanguage}}>{children}</LanguageContext.Provider>;
}
export function useLanguage(){
  const context=useContext(LanguageContext);
  return {...context,t:value=>translate(value,context.language)};
}
export function T({children}){
  const {language}=useLanguage();
  return translate(children,language);
}
export function LanguageSelect(){
  const {language,setLanguage}=useLanguage();
  return <label className="language-control"><span><T>Language</T></span>
    <select aria-label="Language / زبان" value={language} onChange={e=>setLanguage(e.target.value)}>
      <option value="en">English</option><option value="ur">اردو</option>
    </select>
  </label>;
}
