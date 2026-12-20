import assert from "node:assert/strict";
import test from "node:test";
import { business, presentationData, environmentLabel } from "./business.js";

test("training branding changes display fields and preserves operational identifiers", () => {
  const record = {branch:{id:1,name:"Police Foundation (Demo)"}, cashier_name:"Demo Cashier", barcode:"DEMO-0001",
    username:"demo.cashier", environment:"demo", demo_mode:true, products:[{name:"methi",name_urdu:null}]};
  const visible = presentationData(record,undefined,true);
  assert.deepEqual(visible,{...record,branch:{id:1,name:"Police Foundation"},cashier_name:"Muhammad Usman",
    products:[{name:"Methi",name_urdu:"میتھی"}]});
  assert.equal(record.branch.name,"Police Foundation (Demo)");
  assert.equal(environmentLabel(record.environment),"Sample records — not live");
  assert.equal(business.trainingLabel,"Sample records — not live");
  assert.equal(presentationData(record).products[0].name,"methi");
});

test("sample owner and cashier names are corrected without changing historic attribution or real records",()=>{
 const old={full_name:"Dildar Ahmed",role:"OWNER",cashier_name:"Demo Owner",employee_id:1};
 assert.deepEqual(presentationData(old,undefined,true),{...old,full_name:"Dildar Cheema",cashier_name:"Dildar Cheema"});
 assert.deepEqual(presentationData(old),old);
 assert.equal(presentationData({full_name:"Ali Raza",role:"CASHIER"},undefined,true).full_name,"Muhammad Usman");
});
