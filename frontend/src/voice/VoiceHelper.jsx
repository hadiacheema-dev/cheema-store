import {useEffect,useRef,useState} from "react";
import {useNavigate} from "react-router-dom";
import {Mic,Send,X} from "lucide-react";
import api from "../services/api";
import {canVisit} from "../routeAccess";
import {failureText} from "../pages/simpleFormat";
import {T,useLanguage} from "../ui/Language";
import {billQuantity,understand} from "./voiceModel";
import {forgetSpokenItem,sendToBill} from "./voiceBill";
import {addedText,amountText,itemName,line,openedText,priceText,stockText} from "./voiceWords";
import "./VoiceHelper.css";

const Speech=globalThis.SpeechRecognition||globalThis.webkitSpeechRecognition;

export default function VoiceHelper({employee}){
  const {language,t}=useLanguage(), ur=language==="ur", navigate=useNavigate();
  const [open,setOpen]=useState(false);
  const [listening,setListening]=useState(false);
  const [busy,setBusy]=useState(false);
  const [said,setSaid]=useState("");
  const [typed,setTyped]=useState("");
  const [speech,setSpeech]=useState(ur?"ur-PK":"en-US");
  const [reply,setReply]=useState(null);
  const recognition=useRef(null);
  useEffect(()=>()=>{recognition.current?.abort();globalThis.speechSynthesis?.cancel();forgetSpokenItem();},[]);

  function answer(text,aloud,extra={}){
    setReply({text,...extra});
    const voices=globalThis.speechSynthesis?.getVoices()||[], voice=voices.find(item=>item.lang.toLowerCase().startsWith(ur?"ur":"en"));
    if(!aloud||!voice)return;
    const words=new SpeechSynthesisUtterance(text);words.voice=voice;words.lang=voice.lang;
    speechSynthesis.cancel();speechSynthesis.speak(words);
  }
  function addItem(product,value,unit,aloud){
    if(!employee.permissions.includes("pos"))return answer(line("noSale",ur),aloud);
    if(product.product_type==="SERVICE")return answer(line("service",ur),aloud);
    const quantity=billQuantity(product,value,unit);
    if(quantity===null)return answer(line(product.product_type==="PACKAGED"?"needCount":"needAmount",ur),aloud);
    if(Number(product.stock_quantity)<Number(quantity))return answer(stockText(product,ur),aloud);
    const taken=sendToBill({product,quantity});
    if(taken===false)return answer(line("busyBill",ur),aloud);
    if(taken===null)navigate("/sales");
    answer(addedText(product,quantity,ur),aloud);
  }
  async function act(text,aloud){
    if(!text.trim()||busy)return;
    setSaid(text);setReply(null);setBusy(true);
    try{
      const products=(await api.get("/products",{timeout:10000})).data;
      const wish=understand(text,products);
      if(wish.kind==="help")answer(line(`help-${wish.topic}`,ur),aloud);
      else if(wish.kind==="tell-owner")answer(line(wish.priceChange?"priceChange":"tell-owner",ur),aloud,{message:wish.message,operation:crypto.randomUUID()});
      else if(wish.kind==="open"){
        if(!canVisit(employee,wish.path))answer(line("noPage",ur),aloud);
        else{navigate(wish.path);answer(openedText(t(wish.label),ur),aloud);}
      }
      else if(wish.kind==="price"||wish.kind==="stock")answer(wish.products.map(item=>(wish.kind==="price"?priceText:stockText)(item,ur)).join("\n"),aloud);
      else if(wish.kind==="add"){
        if(wish.products.length===1)addItem(wish.products[0],wish.value,wish.unit,aloud);
        else answer(line("choose",ur),aloud,{choices:wish.products,value:wish.value,unit:wish.unit});
      }
      else answer(line(wish.kind,ur),aloud);
    }catch(failure){answer(t(failureText(failure)),false);}
    finally{setBusy(false);}
  }
  function listen(){
    if(listening){recognition.current?.stop();return;}
    if(!Speech)return answer(line("offline",ur),false);
    globalThis.speechSynthesis?.cancel();
    const session=new Speech();let heard="";
    session.lang=speech;session.interimResults=true;session.maxAlternatives=1;
    session.onresult=event=>{heard=[...event.results].map(result=>result[0].transcript).join(" ");setSaid(heard);};
    session.onerror=event=>{if(event.error==="aborted")return;heard="";answer(line(event.error==="no-speech"?"no-speech":["not-allowed","audio-capture"].includes(event.error)?"blocked":"offline",ur),false);};
    session.onend=()=>{setListening(false);if(heard)act(heard,true);};
    recognition.current=session;setSaid("");setReply(null);
    try{session.start();setListening(true);}catch{answer(line("offline",ur),false);}
  }
  async function tellOwner(){
    setBusy(true);
    try{await api.post("/voice/messages",{operation_id:reply.operation,message:reply.message},{timeout:10000});answer(line("sent",ur),false);}
    catch(failure){setReply(current=>({...current,error:t(failureText(failure))}));}
    finally{setBusy(false);}
  }
  function close(){recognition.current?.abort();globalThis.speechSynthesis?.cancel();setListening(false);setOpen(false);}

  return <div className="voice">
    <button type="button" className="voice-open" aria-expanded={open} aria-label={t("Voice help")} onClick={()=>open?close():setOpen(true)}><Mic size={20}/><span><T>Voice help</T></span></button>
    {open&&<section className="voice-panel" role="dialog" aria-label={t("Voice help")} onKeyDown={event=>{if(event.key==="Escape")close();}}>
      <header><h2><T>Voice help</T></h2><button type="button" aria-label={t("Close")} onClick={close}><X/></button></header>
      <div className="voice-talk">
        <button type="button" className={`voice-mic${listening?" voice-mic--on":""}`} aria-pressed={listening} disabled={busy} onClick={listen}><Mic size={34}/><span><T>{listening?"Listening… tap to stop":"Tap and speak"}</T></span></button>
        <label><span><T>I will speak</T></span><select value={speech} onChange={event=>setSpeech(event.target.value)}><option value="ur-PK">اردو</option><option value="en-US">English</option></select></label>
      </div>
      <div aria-live="polite">
        {said&&<p className="voice-said" dir="auto">{said}</p>}
        {busy&&!reply&&<p><T>Loading…</T></p>}
        {reply&&<div className="voice-reply"><p>{reply.text}</p>
          {reply.choices&&<div className="voice-choices">{reply.choices.map(product=><button type="button" key={product.id} onClick={()=>addItem(product,reply.value,reply.unit,false)}>
            {itemName(product,ur)}{billQuantity(product,reply.value,reply.unit)!==null&&<small>{amountText(product,billQuantity(product,reply.value,reply.unit),ur)}</small>}</button>)}</div>}
          {reply.message&&<><blockquote dir="auto">{reply.message}</blockquote><button type="button" className="voice-send" disabled={busy} onClick={tellOwner}><T>Send to owner</T></button></>}
          {reply.error&&<p className="error" role="alert">{reply.error}</p>}
        </div>}
      </div>
      <form onSubmit={event=>{event.preventDefault();act(typed,false);setTyped("");}}>
        <input value={typed} maxLength={300} dir="auto" aria-label={t("Or type here")} placeholder={t("Or type here")} onChange={event=>setTyped(event.target.value)}/>
        <button type="submit" aria-label={t("Ask")} disabled={busy||!typed.trim()}><Send size={20}/></button>
      </form>
      <div className="voice-tries"><span><T>Try</T></span>{(ur?["سو گرام ہلدی","چینی کی قیمت","رسیدیں کھولو"]:["100 gram haldi","Price of sugar","Open receipts"]).map(text=>
        <button type="button" key={text} disabled={busy} onClick={()=>act(text,false)}>{text}</button>)}</div>
      <small className="voice-note"><T>Your browser may use the internet to turn speech into text.</T></small>
    </section>}
  </div>;
}
