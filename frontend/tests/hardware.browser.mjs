import assert from "node:assert/strict";
import { setTimeout as delay } from "node:timers/promises";

const [base, port, username, password] = process.argv.slice(2);
assert.equal(new URL(base).hostname, "127.0.0.1");
assert.equal((await fetch(base + "/system/mode").then(res => res.json())).demo_mode, true);
const target = await fetch(`http://127.0.0.1:${port}/json/new?${encodeURIComponent("about:blank")}`,
  { method: "PUT" }).then(response => response.json());
const socket = new WebSocket(target.webSocketDebuggerUrl);
await new Promise((resolve, reject) => {
  socket.addEventListener("open", resolve, { once: true });
  socket.addEventListener("error", reject, { once: true });
});
let id = 0;
const pending = new Map();
socket.addEventListener("message", ({ data }) => {
  const reply = JSON.parse(data);
  if (!pending.has(reply.id)) return;
  const { resolve, reject, timer } = pending.get(reply.id);
  pending.delete(reply.id);
  clearTimeout(timer);
  if (reply.error) reject(new Error(reply.error.message));
  else resolve(reply.result);
});
function send(method, params) {
  return new Promise((resolve, reject) => {
    const requestId = ++id;
    const timer = setTimeout(() => reject(new Error(method + " timed out")), 10000);
    pending.set(requestId, { resolve, reject, timer });
    socket.send(JSON.stringify({ id: requestId, method, params }));
  });
}
async function evaluate(expression) {
  const result = await send("Runtime.evaluate", { expression, returnByValue: true });
  assert.ok(!result.exceptionDetails, result.exceptionDetails?.text);
  return result.result.value;
}
async function waitFor(expression) {
  for (let attempt = 0; attempt < 100; attempt++) {
    if (await evaluate(expression)) return;
    await delay(100);
  }
  throw new Error("Browser condition timed out: " + expression);
}

async function fill(selector, value, tag = "Input") {
  await evaluate(`(() => {
    const field = document.querySelector(${JSON.stringify(selector)});
    Object.getOwnPropertyDescriptor(window["HTML" + ${JSON.stringify(tag)} + "Element"].prototype, "value")
      .set.call(field, ${JSON.stringify(value)});
    field.dispatchEvent(new Event(${JSON.stringify(tag === "Select" ? "change" : "input")}, { bubbles: true }));
  })()`);
}
async function click(selector) {
  await evaluate(`document.querySelector(${JSON.stringify(selector)}).click()`);
}
async function button(label) {
  await evaluate(`Array.from(document.querySelectorAll('button')).find(button =>
    button.textContent.trim() === ${JSON.stringify(label)}).click()`);
}
async function navigate(path) {
  await send("Page.navigate", {url: base + path});
}
async function signIn(user) {
  await waitFor("Boolean(document.querySelector('.employee-login'))");
  await fill('.employee-login [name=username]', user);
  await fill('.employee-login [name=password]', password);
  await click('.employee-login button.primary-btn');
  await waitFor("Boolean(document.querySelector('.sidebar'))");
}
const barcode = ".pos-workspace input[autocomplete=off]";
async function scan(value, key) {
  await fill(barcode, value);
  await evaluate(`document.querySelector(${JSON.stringify(barcode)}).focus()`);
  for (const type of ["keyDown", "keyUp"]) {
    await send("Input.dispatchKeyEvent", {type,key,code:key,windowsVirtualKeyCode:key === "Tab" ? 9 : 13});
  }
}
async function pageResult(expression) {
  const result = await send("Runtime.evaluate", {expression, returnByValue:true, awaitPromise:true});
  assert.ok(!result.exceptionDetails, result.exceptionDetails?.text);
  return result.result.value;
}
try {
  await send("Emulation.setDeviceMetricsOverride", {width:1280,height:900,deviceScaleFactor:1,mobile:false});
  await navigate("/hardware");
  await signIn(username);
  await waitFor("Boolean(document.querySelector('.hardware-page'))");
  const fixture = await pageResult("fetch('/inventory/branch').then(response => response.json())");
  assert.equal(fixture.name, "Inventory Validation Test Branch");
  await fill(".hardware-page select", "tab", "Select");
  await click(".hardware-page form button[type=submit]");
  await waitFor("document.querySelector('.hardware-notice')?.innerText.includes('saved')");
  await navigate("/sales");
  await waitFor("Boolean(document.activeElement?.closest('.pos-workspace'))");
  await scan("012345678905", "Enter");
  await scan("012345678905", "Tab");
  await scan("1001", "Enter");
  await waitFor(`document.querySelector('input[aria-label="Quantity for Test Retail Pack"]')?.value === '2'`);
  await waitFor(`document.querySelector('input[aria-label="Quantity for Wheat"]')?.value === ''`);
  await scan("000000000000", "Enter");
  await waitFor("document.querySelector('.pos-page [role=alert]')?.innerText.includes('Barcode not found')");
  await fill(barcode, "1001");
  await button("Scan / Add");
  await waitFor("!document.querySelector('.pos-page [role=alert]')");
  await fill('select[aria-label="Unit for Wheat"]', "gram", "Select");
  await fill('input[aria-label="Quantity for Wheat"]', "250");
  await fill(".pos-payment input[inputmode=decimal]", "500");
  await waitFor("document.querySelector('.pos-payment button.primary-btn')?.matches(':enabled')");
  await evaluate(`(() => {
    const checkout = document.querySelector('.pos-payment button.primary-btn');
    checkout.click();
    checkout.click();
  })()`);
  await waitFor("Boolean(document.querySelector('.pos-receipt'))");
  const sales = await pageResult("fetch('/pos/sales').then(response => response.json())");
  assert.equal(sales.sales.length, 1);
  const invoice = sales.sales[0].invoice_number;
  const issued = await evaluate("document.querySelector('.pos-receipt').innerText");
  assert.ok(issued.includes(invoice));
  assert.match(issued, /[\u0600-\u06ff]/);
  assert.match(issued, /Test Retail Pack/);
  await evaluate("window.print = () => { throw new Error('isolated print dialog failure'); }");
  await button("Print / Reprint Receipt");
  await waitFor("document.querySelector('.pos-receipt-panel [role=alert]')?.innerText.includes('completed sale is unchanged')");
  for (const [paper, width] of [["58",58],["80",80],["a4",190]]) {
    await fill(".pos-receipt-panel select", paper, "Select");
    await send("Emulation.setEmulatedMedia", {media:"print"});
    const actual = await evaluate(`document.querySelector('.pos-receipt--${paper}').getBoundingClientRect().width`);
    assert.ok(Math.abs(actual - width * 96 / 25.4) < 2, [paper, actual]);
    await send("Emulation.setEmulatedMedia", {media:""});
  }
  await button("Close receipt");
  await button("Sales History");
  await waitFor("Boolean(document.querySelector('.pos-page table tbody button'))");
  await button("View / Reprint");
  await waitFor(`document.querySelector('.pos-receipt')?.innerText.includes(${JSON.stringify(invoice)})`);
  await evaluate("window.print = () => { window.reprinted = true; }");
  await button("Print / Reprint Receipt");
  assert.equal(await evaluate("window.reprinted"), true);
  assert.equal((await pageResult("fetch('/pos/sales').then(response => response.json())")).sales.length, 1);
  await pageResult("fetch('/auth/logout', {method:'POST'}).then(response => response.status)");
  await navigate("/hardware");
  await signIn("test.cashier");
  assert.equal(await evaluate(`Boolean(document.querySelector('.sidebar a[href="/hardware"]'))`), false);
  await waitFor("document.body.innerText.includes('Owner permission is required')");
  assert.equal(await pageResult(`fetch('/hardware/drawer-openings/manual', {method:"POST",
    headers:{"Content-Type":"application/json"},body:'{"reason":"Unauthorized fixture probe"}'})
    .then(response => response.status)`),403);
  console.log("Hardware browser checks passed: authorization, Enter/Tab and rapid scans, unknown/manual entry, weights and packages, one sale, bilingual receipt, 58/80/A4, print failure and reprint.");
} finally {
  socket.close();
}
