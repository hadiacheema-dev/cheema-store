import test from "node:test";
import assert from "node:assert/strict";
import {attentionValues, matchesTransfer} from "./attentionModel.js";

const end = "2026-12-15";
const make = (metrics,names=["PF"]) => ({
  end, branches:names.map(name => ({name})),
  operations:names.flatMap(branch => Object.entries(metrics).map(([metric,value]) =>
    ({branch,section:"Attention",metric,value})))
});

test("stock distinguishes current zero, missing and historical values", () => {
  const data = make({"Out of stock":"0","Low stock":null});
  assert.equal(attentionValues(data,"out",end).total,0n);
  assert.equal(attentionValues(data,"low",end).total,null);
  assert.equal(attentionValues(data,"out","2026-12-16").total,null);
  assert.equal(attentionValues(data,"payments",end).missing,true);
});
test("Udhaar stays in exact paisa and digital counts sum across authorized sites", () => {
  const data = make({"Overdue customer balance":"9007199254740993","Digital customer payments to review":"2"},["PF","PWD","GT"]);
  assert.equal(attentionValues(data,"overdue",end).total,27021597764222979n);
  assert.equal(attentionValues(data,"payments",end).total,6n);
});
test("overlapping stock and overdue flags never inflate transfer totals", () => {
  const metrics = {"Transfers awaiting approval":"2","Transfers awaiting receipt":"3","Partially received transfers":"1",
    "Pending stock transfers":"2","Unresolved transfer discrepancies":"1","Overdue transfers":"3"};
  assert.equal(attentionValues(make(metrics),"pending",end).total,6n);
  assert.equal(attentionValues(make(metrics),"issues",end).total,1n);
  const combined = attentionValues(make(metrics,["PF","GT"]),"pending",end);
  assert.equal(combined.split,true);
  assert.equal(combined.total,null);
  assert.deepEqual(combined.branches.map(r=>r.value),[6n,6n]);
  const items = [{state:"DRAFT",kind:"STOCK"},{state:"DISPATCHED",overdue:true},{state:"DISPUTED",overdue:true},{state:"RECEIVED"}];
  assert.deepEqual(items.filter(item=>matchesTransfer(item,"pending")),items.slice(0,2));
  assert.deepEqual(items.filter(item=>matchesTransfer(item,"issues")),items.slice(1,3));
});
