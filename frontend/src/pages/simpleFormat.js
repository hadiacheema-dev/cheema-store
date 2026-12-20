const whole=new Intl.NumberFormat("en-PK",{maximumFractionDigits:0});
const exact=new Intl.NumberFormat("en-PK",{maximumFractionDigits:2});

// Reports send whole paisa as text. Product and bill prices are already in rupees.
export const rsPaisa=value=>value==null?"—":(Number(value)<0?"- ":"")+"Rs "+whole.format(Math.abs(Number(value))/100);
export const rs=value=>value==null||value===""?"—":"Rs "+exact.format(Number(value));

// The three-decimal quantities used by stock, compared without rounding errors.
export function thousandths(text){
  const match=/^(\d{1,9})(?:\.(\d{1,3})0*)?$/.exec(String(text).trim());
  return match?Number(match[1])*1000+Number((match[2]??"").padEnd(3,"0")):null;
}
export const fromThousandths=value=>String(value/1000);
export const failureText=failure=>failure.response?.data?.error?.fields?.[0]?.message||failure.response?.data?.error?.message
  ||"Cannot reach the store system. Please try again.";
export const scopeParams=scope=>scope==="all"?{consolidated:true}:{branch_id:scope};
const karachiDay=new Intl.DateTimeFormat("en-CA",{timeZone:"Asia/Karachi"});
export const shopDay=(daysAgo=0)=>karachiDay.format(new Date(Date.now()-daysAgo*86400000));
