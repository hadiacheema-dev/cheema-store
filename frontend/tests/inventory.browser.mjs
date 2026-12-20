import assert from "node:assert/strict";
import { randomUUID } from "node:crypto";
import { setTimeout as delay } from "node:timers/promises";

const frontend = process.env.INVENTORY_BROWSER_FRONTEND ?? "http://127.0.0.1:5173";
const backend = process.env.INVENTORY_BROWSER_BACKEND ?? "http://127.0.0.1:8000";
const debugPort = process.env.INVENTORY_BROWSER_PORT ?? "9339";
const mode = await fetch(backend + "/system/mode").then(response => response.json());
assert.equal(mode.demo_mode, true, "Browser writes require an isolated demo fixture");
const login = await fetch(backend + "/auth/login", {
  method: "POST", headers: { "Content-Type": "application/json" },
  body: JSON.stringify({ username: "test.owner", password: "IsolatedFixtureOnly-8!" })
});
assert.equal(login.status, 200);
const cookie = login.headers.get("set-cookie").split(";")[0];
const authenticatedFetch = path => fetch(path, { headers: { cookie } });
const fixture = await authenticatedFetch(backend + "/inventory/branch").then(response => response.json());
assert.equal(fixture.name, "Inventory Validation Test Branch", "Start the backend with the isolated browser test database");
const targetResponse = await fetch(`http://127.0.0.1:${debugPort}/json/new?${encodeURIComponent(frontend)}`, { method: "PUT" });
assert.equal(targetResponse.status, 200, "Create an isolated browser tab for this run");
const target = await targetResponse.json();
assert.equal(target.type, "page");
assert.ok(target.url.startsWith(frontend), "Browser tab must open the configured frontend");
const socket = new WebSocket(target.webSocketDebuggerUrl);
await new Promise((resolve, reject) => {
  socket.addEventListener("open", resolve, { once: true });
  socket.addEventListener("error", reject, { once: true });
});

let sequence = 0;
const pending = new Map();
const barcodeNetwork = [];
const barcode = randomUUID().replaceAll("-", "");
let writes = 0;
let lookupReads = 0;
let nextFailure = null;
let unexpected;

function send(method, params = {}) {
  return new Promise((resolve, reject) => {
    const id = ++sequence;
    const timeout = setTimeout(() => {
      pending.delete(id);
      reject(new Error(`${method} timed out`));
    }, 10000);
    pending.set(id, { resolve, reject, timeout });
    socket.send(JSON.stringify({ method, params, id }));
  });
}

async function intercept({ requestId, request, responseStatusCode }) {
  if (request.method === "POST" && request.url === backend + "/pos/sales" && responseStatusCode === 200) {
    await send("Fetch.failRequest", { requestId, errorReason: "ConnectionReset" });
    return;
  }
  if (request.method === "GET" && request.url.startsWith(backend + "/inventory/barcode?")) {
    lookupReads++;
    await delay(600);
  }
  if (request.method !== "POST") {
    await send("Fetch.continueRequest", { requestId });
    return;
  }
  writes++;
  const failure = nextFailure;
  nextFailure = null;
  await delay(300);
  if (failure === "connection") {
    await send("Fetch.failRequest", { requestId, errorReason: "ConnectionRefused" });
  } else if (failure) {
    const responseCode = failure === "database_unavailable" ? 503 : 500;
    await send("Fetch.fulfillRequest", {
      requestId, responseCode,
      responseHeaders: [
        { name: "content-type", value: "application/json" },
        { name: "access-control-allow-origin", value: frontend },
        { name: "access-control-allow-credentials", value: "true" }
      ],
      body: Buffer.from(JSON.stringify({ detail: "private SQL", error: { code: failure, fields: [] } })).toString("base64")
    });
  } else {
    await send("Fetch.continueRequest", { requestId });
  }
}

socket.addEventListener("message", ({ data }) => {
  const reply = JSON.parse(data);
  if (reply.method === "Network.responseReceived" && reply.params.response.url.includes("/inventory/barcode")) {
    barcodeNetwork.push({ url: reply.params.response.url, status: reply.params.response.status });
  }
  if (reply.method === "Network.loadingFailed" && reply.params.requestId) {
    barcodeNetwork.push({ failed: reply.params.errorText });
  }
  if (reply.method === "Fetch.requestPaused") {
    intercept(reply.params).catch(error => { unexpected = error; });
    return;
  }
  const request = pending.get(reply.id);
  if (!request) return;
  pending.delete(reply.id);
  clearTimeout(request.timeout);
  if (reply.error) request.reject(new Error(reply.error.message));
  else request.resolve(reply.result);
});

async function evaluate(expression) {
  if (unexpected) throw unexpected;
  const result = await send("Runtime.evaluate", { expression, returnByValue: true });
  if (result.exceptionDetails) throw new Error(result.exceptionDetails.exception?.description);
  return result.result.value;
}

async function until(expression) {
  for (let attempt = 0; attempt < 80; attempt++) {
    if (await evaluate(expression)) return;
    await delay(100);
  }
  const state = await evaluate(`JSON.stringify({
    url: location.href,
    alert: document.querySelector('.purchase-page [role=alert]')?.innerText || '',
    lookup: document.querySelector('#inventory-barcode')?.innerText || '',
    input: document.querySelector('#inventory-barcode input')?.value || ''
  })`);
  throw new Error(`Expected browser state: ${expression}; state=${state}; barcode network=${JSON.stringify(barcodeNetwork)}`);
}

async function verifyPrint(selector) {
  try {
    await send("Emulation.setEmulatedMedia", {media: "print"});
    try {
      assert.equal(await evaluate("document.querySelector('.training-indicator')?.textContent"), "Training environment — sample data");
      assert.ok(await evaluate("document.querySelector('.training-indicator')?.getClientRects().length > 0"));
    } finally { await send("Emulation.setEmulatedMedia", {media: ""}); }
    const pdf = await send("Page.printToPDF", {printBackground: true});
    assert.ok(pdf.data.length > 100);
  } catch (error) {
    if (error.message !== "Printing is not available") throw error;
    await send("Emulation.setEmulatedMedia", {media: "print"});
    try {
      assert.ok(await evaluate(`Boolean(document.querySelector(${JSON.stringify(selector)})?.getClientRects().length)`));
      console.log(`Verified print layout for ${selector}. The browser could not generate a PDF.`);
    } finally {
      await send("Emulation.setEmulatedMedia", {media: ""});
    }
  }
}

async function field(name, value) {
  await evaluate(`(() => {
    const control = document.querySelector('dialog [name="${name}"]');
    const prototype = control.tagName === "SELECT" ? HTMLSelectElement.prototype : HTMLInputElement.prototype;
    Object.getOwnPropertyDescriptor(prototype, "value").set.call(control, ${JSON.stringify(value)});
    control.dispatchEvent(new Event(control.tagName === "SELECT" ? "change" : "input", { bubbles: true }));
  })()`);
}

const click = selector => evaluate(`document.querySelector(${JSON.stringify(selector)}).click()`);
const submit = () => click("dialog button[type=submit]");
const editOpen = "Boolean(document.querySelector('dialog[open]'))";
const alertIncludes = text => `document.querySelector('[role=alert]')?.innerText.includes(${JSON.stringify(text)})`;

async function press(key) {
  const code = key === "Enter" ? 13 : 9;
  await send("Input.dispatchKeyEvent", { type: "keyDown", key, code: key, windowsVirtualKeyCode: code });
  await send("Input.dispatchKeyEvent", { type: "keyUp", key, code: key, windowsVirtualKeyCode: code });
}

async function scannerKeys(value, suffix = "Enter") {
  for (const character of value) await send("Input.insertText", { text: character });
  await press(suffix);
}

async function checkField(name, text, focus = false) {
  const control = `document.querySelector('dialog [name="${name}"]')`;
  const description = `document.getElementById(${control}.getAttribute('aria-describedby'))`;
  await until(`${description}?.innerText.includes(${JSON.stringify(text)})`);
  assert.ok(await evaluate(`${description}.querySelector('[lang=ur][dir=rtl]').innerText.length > 0`));
  if (focus) await until(`document.activeElement === ${control}`);
}

try {
  await send("Page.enable");
  await send("Network.enable");
  await send("Emulation.setDeviceMetricsOverride", { width: 390, height: 820, deviceScaleFactor: 1, mobile: false });
  await send("Page.navigate", { url: frontend + "/inventory" });
  await until("Boolean(document.querySelector('.employee-login'))");
  await until("document.querySelector('.training-indicator')?.textContent === 'Training environment — sample data'");
  assert.equal(await evaluate("document.title"),"Cheema Atta Chakki & Store");
  await evaluate(`(() => {
    for (const [name,value] of [["username","test.owner"],["password","IsolatedFixtureOnly-8!"]]) {
      const input = document.querySelector('.employee-login [name="' + name + '"]');
      Object.getOwnPropertyDescriptor(HTMLInputElement.prototype,"value").set.call(input,value);
      input.dispatchEvent(new Event("input",{bubbles:true}));
    }
  })()`);
  await click(".employee-login button[type=submit], .employee-login button.primary-btn");
  await until("document.querySelector('.inv-branch')?.innerText === 'Inventory Validation Test Branch'");
  await click(".inv-heading button");
  await until(editOpen);
  await field("name", " ");
  await field("stock_quantity", "-1");
  await field("purchase_price", "0");
  await field("selling_price", "-1");
  await submit();
  await checkField("name", "Please enter the product name.", true);
  await checkField("stock_quantity", "Stock quantity cannot be negative.");
  await checkField("purchase_price", "Purchase price must be greater than zero.");
  await checkField("selling_price", "Selling price must be greater than zero.");
  await field("name", "Test Validation");
  await until("!document.querySelector('dialog [name=name]').hasAttribute('aria-invalid')");
  await field("stock_quantity", "0");
  await field("purchase_price", "100");
  await field("selling_price", "100.001");
  await submit();
  await checkField("selling_price", "Use up to 2 decimal places.", true);
  await field("selling_price", "100");
  await submit();
  await checkField("selling_price", "Selling price must be greater than purchase price.", true);

  await field("product_type", "PACKAGED");
  await field("stock_quantity", "1.5");
  await field("purchase_price", "100");
  await field("selling_price", "120");
  await field("pack_size", "50");
  await submit();
  await checkField("stock_quantity", "Enter a whole number of packets.", true);
  await checkField("pack_unit", "Please select the pack size unit.");
  await field("stock_quantity", "0");
  await field("pack_unit", "gram");
  await click("dialog summary");
  await field("minimum_stock", "-1");
  await click("dialog summary");
  await submit();
  await checkField("minimum_stock", "Minimum stock cannot be negative.", true);
  assert.ok(await evaluate("document.querySelector('.inv-advanced').open"));

  await field("product_type", "SERVICE");
  assert.equal(await evaluate("Boolean(document.querySelector('dialog [name=purchase_price]'))"), false);
  await field("selling_price", "0");
  await submit();
  await checkField("selling_price", "Grinding charge must be greater than zero.", true);
  await field("selling_price", "25.50");
  await field("barcode", "0000700");
  await submit();
  await checkField("barcode", "This barcode is already assigned to another product.", true);
  assert.equal(await evaluate("document.querySelector('dialog [name=selling_price]').value"), "25.50");

  await field("barcode", barcode);
  await send("Fetch.enable", { patterns: [{ urlPattern: backend + "/products", requestStage: "Request" }] });
  for (const [failure, expected] of [
    ["connection", "Cannot connect to the store system."],
    ["database_unavailable", "The local store database"],
    ["server_failure", "Unable to save. Please try again."]
  ]) {
    nextFailure = failure;
    await submit();
    await until(alertIncludes(expected));
    assert.equal(await evaluate(editOpen), true);
    assert.equal(await evaluate("document.querySelector('dialog [name=barcode]').value"), barcode);
    assert.equal(await evaluate("document.querySelector('dialog [name=selling_price]').value"), "25.50");
    assert.equal(await evaluate("document.body.innerText.includes('private SQL')"), false);
    assert.equal(await evaluate("Boolean(document.querySelector('.inv-notice--success'))"), false);
  }

  await evaluate("Object.defineProperty(navigator,'onLine',{configurable:true,value:false}); window.dispatchEvent(new Event('offline'));");
  await until("Boolean(document.querySelector('.inv-notice--offline'))");
  const previousWrites = writes;
  await evaluate("document.querySelector('dialog form').requestSubmit(); document.querySelector('dialog form').requestSubmit();");
  await until("document.querySelector('dialog button[type=submit]')?.innerText.includes('Saving')");
  await until("document.querySelector('.inv-notice--success')?.innerText === 'Product added.'");
  assert.equal(writes - previousWrites, 1);
  const products = await authenticatedFetch(backend + "/products").then(response => response.json());
  assert.equal(products.filter(product => product.barcode === barcode && product.selling_price === "25.50").length, 1);
  await send("Fetch.disable");

  await send("Network.setBlockedURLs", { urls: [backend + "/products*", backend + "/inventory/branch"] });
  await send("Page.reload");
  await until(alertIncludes("Cannot connect to the store system."));
  await send("Network.setBlockedURLs", { urls: [] });
  await click(".inv-empty button");
  await until("Boolean(document.querySelector('.inv-table'))");
  assert.ok(await evaluate("document.documentElement.scrollWidth <= innerWidth"));
  console.log("Browser verification passed for inline bilingual errors, focus, retained values, duplicate barcode, connection and database failures, retry and duplicate-submit prevention.");

  await click("#inventory-barcode-toggle");
  const scanInput = "#inventory-barcode input[type=text]";
  await until(`document.activeElement === document.querySelector('${scanInput}')`);
  await send("Fetch.enable", { patterns: [{ urlPattern: backend + "/inventory/barcode?*", requestStage: "Request" }] });
  await scannerKeys("1001");
  await scannerKeys("1001");
  await until("document.querySelector('.inv-barcode-product')?.innerText.includes('Wheat')");
  assert.equal(lookupReads, 1);
  assert.ok(await evaluate("document.querySelector('.inv-barcode-product').innerText.includes('500 kg')"));
  assert.ok(await evaluate("document.querySelector('.inv-barcode-product').innerText.includes('165.00')"));
  assert.equal(await evaluate(`document.querySelector('${scanInput}').value`), "");
  await send("Fetch.disable");

  // Manual lookup preserves the UPC's leading zero.
  await send("Input.insertText", { text: "012345678905" });
  await click(".inv-barcode-controls button");
  await until("document.querySelector('.inv-barcode-product')?.innerText.includes('012345678905')");
  assert.ok(await evaluate("document.querySelector('.inv-barcode-product').innerText.includes('Packaged product')"));
  await scannerKeys(barcode);
  await until("document.querySelector('.inv-barcode-product')?.innerText.includes('Grinding service')");
  assert.ok(await evaluate("document.querySelector('.inv-barcode-product').innerText.includes('No owned stock')"));

  await click(".inv-barcode-suffix input");
  await evaluate(`document.querySelector('${scanInput}').focus()`);
  await scannerKeys("100", "Tab");
  await until(alertIncludes("Product not found. Please check the barcode."));
  assert.ok(await evaluate("document.querySelector('#inventory-barcode [role=alert] [lang=ur]').innerText.length > 0"));
  await scannerKeys("BRANCH-ONLY", "Tab");
  await until(alertIncludes("This product is unavailable at Inventory Validation Test Branch."));
  assert.ok(await evaluate("!document.querySelector('#inventory-barcode').innerText.includes('Private Fixture')"));

  await evaluate("Object.defineProperty(navigator,'onLine',{configurable:true,value:false}); window.dispatchEvent(new Event('offline'));");
  await until("Boolean(document.querySelector('.inv-notice--offline'))");
  await send("Network.setBlockedURLs", { urls: [backend + "/inventory/barcode?*"] });
  await scannerKeys("1001");
  await until(alertIncludes("Cannot connect to the store system."));
  await send("Network.setBlockedURLs", { urls: [] });
  await click(".inv-barcode-result button");
  await until("document.querySelector('.inv-barcode-product')?.innerText.includes('Wheat')");
  await evaluate("document.querySelector('.inv-search input').focus()");
  await send("Input.insertText", { text: "Wheat" });
  await press("Enter");
  assert.equal(await evaluate("document.querySelector('.inv-search input').value"), "Wheat");
  assert.equal(await evaluate("document.querySelectorAll('.inv-table tbody tr').length"), 1);
  await click(".inv-edit");
  await until(editOpen);
  assert.equal(await evaluate("document.querySelector('dialog [name=barcode]').readOnly"), true);
  await evaluate("document.querySelector('dialog [name=barcode]').focus()");
  await scannerKeys("0000999");
  assert.equal(await evaluate("document.querySelector('dialog [name=barcode]').value"), "1001");
  assert.equal(await evaluate(editOpen), true);
  await click(".inv-change-barcode");
  await until("!document.querySelector('dialog [name=barcode]').readOnly && document.activeElement.name === 'barcode'");
  const editedBarcode = "000" + randomUUID().replaceAll("-", "");
  await scannerKeys(editedBarcode);
  assert.equal(await evaluate("document.querySelector('dialog [name=barcode]').value"), editedBarcode);
  assert.equal(await evaluate(editOpen), true);
  await click("dialog [aria-label='Close editor']");
  assert.equal((await authenticatedFetch(backend + "/inventory/barcode?barcode=1001").then(response => response.json())).barcode, "1001");

  await click(".inv-heading button");
  await until(editOpen);
  await field("name", "Test scanned item");
  await field("stock_quantity", "0");
  await field("purchase_price", "90");
  await field("selling_price", "100");
  await evaluate("document.querySelector('dialog [name=barcode]').focus()");
  await scannerKeys(editedBarcode);
  assert.equal(await evaluate(editOpen), true);
  assert.equal(await evaluate("document.querySelector('dialog [name=barcode]').value"), editedBarcode);
  await press("Tab");
  assert.equal(await evaluate("document.activeElement.name"), "unit");
  await submit();
  await until("document.querySelector('.inv-notice--success')?.innerText === 'Product added.'");
  console.log("Browser scanner checks passed for HID-style input, Enter and Tab suffixes, exact and private branch lookup, retry, and Add/Edit barcode protection.");

  const rowAction = label => evaluate(`(() => {
    const row = document.querySelector('.inv-table tbody tr:first-child');
    const menu = row.querySelector('details');
    if (["History", "Archive", "Restore"].includes(${JSON.stringify(label)})) menu.open = true;
    [...row.querySelectorAll('button')].find(button => button.innerText === ${JSON.stringify(label)}).click();
  })()`);
  await rowAction("Adjust Stock");
  await until("document.querySelector('dialog[open] h2')?.textContent.includes('Adjust Stock')");
  await field("adjustment_quantity", "1.125");
  await submit();
  await until(alertIncludes("Enter a reason."));
  await field("adjustment_reason_choice", "Stock count correction");
  await until("document.querySelector('dialog output')?.textContent.includes('501.125 kg')");
  await submit();
  await until("document.querySelector('.inv-notice--success')?.innerText === 'Stock adjustment recorded.'");
  await rowAction("History");
  await until("document.querySelector('.inv-movement-list')?.innerText.includes('Stock count correction')");
  assert.ok(await evaluate("document.querySelector('.inv-movement-list').innerText.includes('+1.125 kg')"));
  assert.ok(await evaluate("document.querySelector('dialog').innerText.includes('Pakistan time (PKT)')"));
  await click("dialog [aria-label='Close stock dialog']");
  await evaluate(`(() => {
    const input = document.querySelector('.inv-search input');
    Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, "value").set.call(input, ${JSON.stringify(editedBarcode)});
    input.dispatchEvent(new Event("input", { bubbles: true }));
  })()`);
  await rowAction("Archive");
  await until("document.querySelector('dialog[open] h2')?.textContent.includes('Archive Product')");
  await submit();
  await until("document.querySelector('.inv-notice--success')?.innerText === 'Product archived.'");
  await click(".inv-stock-view button");
  await rowAction("History");
  await until("document.querySelector('.inv-movement-list')?.innerText.includes('Opening stock')");
  await click("dialog [aria-label='Close stock dialog']");
  await rowAction("Restore");
  await until("document.querySelector('dialog[open] h2')?.textContent.includes('Restore Product')");
  await submit();
  await until("document.querySelector('.inv-notice--success')?.innerText === 'Product restored.'");
  console.log("Browser stock checks passed for adjustment preview, required reason, Pakistan time, archive history and restore.");

  await click('.sidebar a[href="/pricing"]');
  await until("Boolean(document.querySelector('.pricing-table'))");
  await evaluate("document.querySelector('.pricing-barcode input').focus()");
  await scannerKeys("1001");
  await until("document.querySelectorAll('.pricing-table tbody tr').length === 1");
  assert.ok(await evaluate("document.querySelector('.pricing-table tbody').innerText.includes('Wheat')"));
  const pricingButton = async (label, scope = ".pricing-table tbody") => {
    const button = `[...document.querySelectorAll(${JSON.stringify(scope + " button:enabled")})]
      .find(button => button.innerText.trim() === ${JSON.stringify(label)})`;
    await until(`(() => { const button=${button}; if (!button) return false; button.click(); return true; })()`);
  };
  const pricingInput = (selector, value) => evaluate(`(() => {
    const control = document.querySelector(${JSON.stringify(selector)});
    Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, "value").set.call(control, ${JSON.stringify(value)});
    control.dispatchEvent(new Event("input", { bubbles: true }));
  })()`);
  await pricingButton("Update Price");
  await until("Boolean(document.querySelector('.pricing-edit-row'))");
  await pricingInput(".pricing-edit-row label:last-child input", "170.00");
  await pricingInput("dialog fieldset > .inv-form-grid input", "Fictional individual price update");
  await pricingButton("Review Changes", "dialog");
  await until("document.querySelector('.pricing-review').textContent.includes('170.00')");
  assert.ok(await evaluate("document.querySelector('.pricing-review').textContent.includes('Gross profit per unit')"));
  await pricingButton("Confirm Price Update", "dialog");
  await until("document.querySelector('.pricing-table tbody')?.innerText.includes('170.00')");
  await pricingButton("Price History");
  await until("document.querySelector('dialog').innerText.includes('Fictional individual price update')");
  await click('dialog button[aria-label="Close price dialog"]');
  await click(".pricing-barcode button:last-child");
  await click('input[aria-label="Select Wheat"]');
  await click('input[aria-label="Select Test Retail Pack"]');
  await pricingButton("Update Selected Prices (2)", ".pricing-page header");
  await until("document.querySelectorAll('.pricing-edit-row').length === 2");
  await pricingInput(".pricing-edit-row:nth-child(1) label:last-child input", "175.00");
  await pricingInput(".pricing-edit-row:nth-child(2) label:last-child input", "125.00");
  await pricingInput("dialog fieldset > .inv-form-grid input", "Fictional bulk price update");
  await pricingButton("Review Changes", "dialog");
  await until("document.querySelectorAll('.pricing-review').length === 2");
  await pricingButton("Confirm Price Update", "dialog");
  await until("document.querySelector('.pricing-table tbody')?.innerText.includes('175.00') && document.querySelector('.pricing-table tbody')?.innerText.includes('125.00')");
  const branchWheat = await authenticatedFetch(backend + "/inventory/barcode?barcode=1001").then(response => response.json());
  assert.equal(branchWheat.stock_quantity, "501.125");
  console.log("Browser pricing checks passed for exact barcode search, individual and bulk review, price history and unchanged stock.");
  await click('.sidebar a[href="/sales"]');
  await until("Boolean(document.activeElement?.closest('.pos-workspace'))");
  await scannerKeys("012345678905");
  await until("document.querySelector('.pos-cart-row')?.innerText.includes('Test Retail Pack')");
  await scannerKeys("012345678905");
  await until("document.querySelector('input[aria-label=\"Quantity for Test Retail Pack\"]')?.value === '2'");
  await scannerKeys("1001");
  await until("Boolean(document.querySelector('input[aria-label=\"Quantity for Wheat\"]'))");
  await pricingInput('input[aria-label="Quantity for Wheat"]', "250");
  await evaluate(`(() => {
    const unit = document.querySelector('select[aria-label="Unit for Wheat"]');
    unit.value = "gram";
    unit.dispatchEvent(new Event("change", {bubbles:true}));
  })()`);
  await until("document.querySelector('.pos-payment').innerText.includes('293.75')");
  await pricingInput(".pos-payment input", "500");
  await until("document.querySelector('.pos-payment').innerText.includes('206.25')");
  await send("Fetch.enable", {patterns: [{urlPattern: backend + "/pos/sales", requestStage: "Response"}]});
  await click(".pos-payment button.primary-btn");
  await until("Boolean(document.querySelector('.pos-page [role=alert]'))");
  await send("Fetch.disable");
  await pricingButton("Check Sale Status", ".pos-page");
  await until("document.querySelector('.pos-receipt')?.innerText.includes('293.75')");
  assert.ok(await evaluate("!document.querySelector('.pos-receipt').innerText.includes('Purchase')"));
  await evaluate("window.print = () => { window.receiptPrinted = true; }");
  await pricingButton("Print / Reprint Receipt", ".pos-receipt-panel");
  assert.equal(await evaluate("window.receiptPrinted"), true);
  await verifyPrint(".pos-receipt");
  await pricingButton("Sales History", ".pos-page header");
  await until("Boolean(document.querySelector('.pos-page table tbody button'))");
  await pricingButton("View / Reprint", ".pos-page table");
  await until("document.querySelector('.pos-receipt')?.innerText.includes('293.75')");
  const recorded = await authenticatedFetch(backend + "/pos/sales").then(response => response.json());
  assert.equal(recorded.sales.length, 1);
  console.log("Browser POS checks passed for repeated HID scans, gram conversion, exact total/change, lost-response recovery, printing and reprinting.");
  await pricingButton("Close receipt", ".pos-receipt-panel");
  await pricingButton("Register", ".pos-page header");
  await until("Boolean(document.activeElement?.closest('.pos-workspace'))");
  await scannerKeys("1001");
  await until("Boolean(document.querySelector('input[aria-label=\"Quantity for Wheat\"]'))");
  await pricingInput('input[aria-label="Quantity for Wheat"]', "1");
  await until("document.querySelector('.pos-payment').innerText.includes('175.00')");
  await evaluate(`(() => {
    const method = document.querySelector(".pos-payment select");
    method.value = "split";
    method.dispatchEvent(new Event("change", {bubbles:true}));
  })()`);
  await until("Boolean(document.querySelector('.payment-allocation'))");
  await evaluate(`(() => {
    const account = document.querySelectorAll(".payment-allocation select")[1];
    account.value = [...account.options].find(option => option.textContent.includes("Test JazzCash")).value;
    account.dispatchEvent(new Event("change", {bubbles:true}));
  })()`);
  await pricingInput(".payment-allocation label:nth-child(3) input", "175");
  await pricingInput(".payment-allocation label:nth-child(4) input", "DEMO-BROWSER-001");
  await send("Network.setBlockedURLs", {urls: ["https://*"]});
  await pricingButton("Record Invoice and Hold Goods", ".pos-payment");
  await until("document.querySelector('.pos-receipt')?.innerText.includes('PENDING VERIFICATION')");
  assert.ok(await evaluate("document.querySelector('.pos-receipt').innerText.includes('Held')"));
  const heldStock = await authenticatedFetch(backend + "/inventory/barcode?barcode=1001").then(response => response.json());
  assert.equal(heldStock.stock_quantity, "500.875");
  await click('.sidebar a[href="/payments"]');
  await until("document.querySelector('.payment-record')?.innerText.includes('DEMO-BROWSER-001')");
  await pricingButton("Review payment", ".payment-record");
  await click(".payment-review input[type=checkbox]");
  await pricingButton("Verify payment", ".payment-review");
  await until("document.querySelector('.held-invoice-actions')?.innerText.includes('PAID')");
  await until("Boolean(document.querySelector('.held-invoice-actions button:enabled'))");
  await pricingButton("Confirm Goods Release", ".held-invoice-actions");
  await until("document.querySelector('.held-invoice-actions')?.innerText.includes('Released')");
  const releasedStock = await authenticatedFetch(backend + "/inventory/barcode?barcode=1001").then(response => response.json());
  assert.equal(releasedStock.stock_quantity, "499.875");
  await send("Network.setBlockedURLs", {urls: []});
  console.log("Browser payment checks passed for offline local checkout, pending receipt, manual verification and authorized stock release.");
  const purchaseInput = async (label, value) => {
    const control = `[...document.querySelectorAll(".purchase-page label")]
      .find(item => item.firstChild?.textContent === ${JSON.stringify(label)})?.querySelector("input:enabled,select:enabled")`;
    await until(`Boolean(${control})`);
    await evaluate(`(() => {
      const field = ${control};
      const setter = Object.getOwnPropertyDescriptor(Object.getPrototypeOf(field), "value").set;
      setter.call(field, ${JSON.stringify(value)});
      field.dispatchEvent(new Event(field.tagName === "SELECT" ? "change" : "input", {bubbles:true}));
    })()`);
  };
  await click('.sidebar a[href="/chakki"]');
  await until("document.querySelector('.purchase-page h1')?.innerText.includes('Chakki Production')");
  await until("Array.from(document.querySelectorAll('.purchase-page button:enabled')).some(button=>button.textContent==='Configure Recipe')");
  await pricingButton("Configure Recipe",".purchase-page");
  await until("document.querySelector('.purchase-page form legend')?.textContent==='New recipe'");
  await purchaseInput("Recipe name","Browser fixture recipe");
  await purchaseInput("Input product IDs","2");
  await purchaseInput("Output product IDs","1");
  await purchaseInput("Minimum primary yield (%)","90");
  await purchaseInput("Maximum primary yield (%)","100");
  await purchaseInput("Normal loss review threshold (kg)","0.1");
  await purchaseInput("Reason or notes","Isolated browser production recipe");
  await pricingButton("Save",".purchase-page form");
  await until("Array.from(document.querySelectorAll('.purchase-page button:enabled')).some(button=>button.textContent==='New Batch')");
  await pricingButton("New Batch",".purchase-page");
  const recipe = await evaluate("Array.from(document.querySelectorAll('.purchase-page select option')).find(o=>o.textContent==='Browser fixture recipe').value");
  await purchaseInput("Recipe",recipe);
  await purchaseInput("Reason or notes","Isolated browser production batch");
  await pricingButton("Save",".purchase-page form");
  await until("document.querySelector('.financial-document article h3')?.innerText.includes('DRAFT')");
  await pricingButton("Start Production",".financial-document");
  await purchaseInput("Wheat (kg)","1");
  await purchaseInput("Reason or notes","Isolated browser raw input");
  await pricingButton("Save",".purchase-page form");
  await until("document.querySelector('.financial-document article h3')?.innerText.includes('IN PROGRESS')");
  await pricingButton("Complete Batch",".financial-document");
  await purchaseInput("Test Flour (kg)","1");
  await purchaseInput("Reason or notes","Isolated browser actual output");
  await pricingButton("Save",".purchase-page form");
  await until("document.querySelector('.financial-document article h3')?.innerText.includes('COMPLETED')");
  await verifyPrint(".financial-document");
  const productionExport=await authenticatedFetch(backend+"/chakki?export=csv");
  assert.equal(productionExport.status,200);
  assert.match(await productionExport.text(),/COMPLETED/);
  await pricingButton("Correct Batch",".financial-document");
  await purchaseInput("Reason or notes","Restore the browser fixture stock");
  await pricingButton("Save",".purchase-page form");
  await until("document.querySelector('.financial-document article h3')?.innerText.includes('CORRECTED')");
  console.log("Browser Chakki checks passed for recipe creation, production approval, correction and CSV export.");
  await click('.sidebar a[href="/suppliers"]');
  await pricingButton("Add Supplier", ".purchase-page");
  await purchaseInput("Business name", "Browser Grain Supplier");
  await until("Boolean(document.querySelector('.purchase-page form button:enabled'))");
  await pricingButton("Save Supplier", ".purchase-page");
  await until("document.querySelector('.purchase-page h2')?.innerText.includes('Browser Grain Supplier')");
  const suppliers = await authenticatedFetch(backend + "/suppliers").then(response => response.json());
  await click('.sidebar a[href="/purchases"]');
  await until("Array.from(document.querySelectorAll('.purchase-page form select[required] option')).some(option=>option.textContent==='Browser Grain Supplier')");
  await purchaseInput("Supplier", String(suppliers.find(supplier=>supplier.name==="Browser Grain Supplier").id));
  await purchaseInput("Supplier invoice", "BROWSER-PUR-001");
  await purchaseInput("Search merchandise", "Wheat");
  await until("Array.from(document.querySelectorAll('.purchase-page form button')).some(button => button.matches(':enabled') && button.innerText.startsWith('Wheat'))");
  await evaluate("Array.from(document.querySelectorAll('.purchase-page form button')).find(button => button.matches(':enabled') && button.innerText.startsWith('Wheat')).click()");
  await until("Array.from(document.querySelectorAll('.purchase-page form label')).some(label => label.firstChild.textContent === 'Quantity')");
  await purchaseInput("Quantity", "2");
  await purchaseInput("Cost per kg (PKR)", "150");
  await pricingButton("Preview total", ".purchase-page form");
  await until("document.querySelector('.purchase-page form').innerText.includes('300.00') && Boolean(document.querySelector('.purchase-page button[value=save]:enabled'))");
  await pricingButton("Save Draft", ".purchase-page form");
  await until("Array.from(document.querySelectorAll('.purchase-page button')).some(button => button.matches(':enabled') && button.innerText.startsWith('BROWSER-PUR-001'))");
  await evaluate("Array.from(document.querySelectorAll('.purchase-page button')).find(button => button.matches(':enabled') && button.innerText.startsWith('BROWSER-PUR-001')).click()");
  await until("Array.from(document.querySelectorAll('.purchase-page button')).some(button => button.matches(':enabled') && button.innerText === 'Confirm Goods Receipt')");
  await evaluate("Array.from(document.querySelectorAll('.purchase-page label')).find(label => label.innerText.includes('Receive selected quantities')).querySelector('input').click()");
  await until("Array.from(document.querySelectorAll('.purchase-page label')).some(label => label.firstChild.textContent === 'Receive Wheat (kg)')");
  await purchaseInput("Receive Wheat (kg)", "1");
  await until("Array.from(document.querySelectorAll('.purchase-page button')).some(button => button.matches(':enabled') && button.innerText === 'Confirm Goods Receipt')");
  await pricingButton("Confirm Goods Receipt", ".purchase-page");
  await until("document.querySelector('.purchase-print')?.innerText.includes('150.00')");
  await until("Array.from(document.querySelectorAll('.purchase-page button')).some(button => button.matches(':enabled') && button.innerText.startsWith('BROWSER-PUR-001'))");
  await evaluate("Array.from(document.querySelectorAll('.purchase-page button')).find(button => button.matches(':enabled') && button.innerText.startsWith('BROWSER-PUR-001')).click()");
  await until("document.querySelector('.purchase-page').innerText.includes('Already received 1 kg')");
  await pricingButton("Confirm Goods Receipt", ".purchase-page");
  await until("!Array.from(document.querySelectorAll('.purchase-page button')).some(button => button.innerText.startsWith('BROWSER-PUR-001'))");
  const receivedStock = await authenticatedFetch(backend + "/inventory/barcode?barcode=1001").then(response => response.json());
  assert.equal(receivedStock.stock_quantity, "501.875");
  await verifyPrint(".purchase-print");
  console.log("Browser purchasing checks passed for suppliers, quote, draft, confirmed receipt, history details and stock.");
  await click('.sidebar a[href="/reports"]');
  await until("document.querySelector('.purchase-page')?.innerText.includes('Recorded profit or loss')");
  await pricingButton("Trial Balance", ".purchase-page");
  await until("Boolean(document.querySelector('.purchase-page tfoot'))");
  const balance = await evaluate("Array.from(document.querySelectorAll('.purchase-page tfoot td')).map(cell => cell.innerText)");
  assert.equal(balance[0], balance[1]);
  await pricingButton("General Ledger", ".purchase-page");
  await until("document.querySelector('.purchase-page')?.innerText.includes('PURCHASE RECEIPT')");
  await pricingButton("Opening Balances", ".purchase-page");
  await until("document.querySelector('.purchase-page')?.innerText.includes('Unverified')");
  await evaluate("Array.from(document.querySelectorAll('.purchase-page tr')).find(row => row.cells[0]?.innerText === 'Inventory').querySelector('button').click()");
  await purchaseInput("Reason and source", "Browser fixture opening verified");
  await pricingButton("Approve Opening Balance", ".purchase-page");
  await until("document.querySelector('.purchase-page')?.innerText.includes('Verified existing')");
  await until("Array.from(document.querySelectorAll('.purchase-page button:enabled')).some(button => button.textContent === 'Migration Reconciliation')");
  await pricingButton("Migration Reconciliation", ".purchase-page");
  await until("document.querySelector('.purchase-page')?.innerText.includes('New transaction journals created by migration 0')");
  console.log("Browser accounting checks passed for Profit and Loss, balanced trial balance, and linked goods receipt journal.");
  await click('.sidebar a[href="/funds"]');
  await until("document.querySelector('.purchase-page')?.innerText.includes('Recorded ledger')");
  await until("Boolean(document.querySelector('.purchase-page select:enabled')) && document.querySelector('.purchase-page').innerText.includes('Test Cash Register')");
  await purchaseInput("Operation", "equity/CAPITAL");
  await until("Array.from(document.querySelectorAll('.purchase-page select option')).some(option => option.textContent === 'Test Cash Register')");
  await purchaseInput("Funds account", await evaluate("Array.from(document.querySelectorAll('.purchase-page select option')).find(o=>o.textContent==='Test Cash Register').value"));
  await purchaseInput("Amount (PKR)", "250");
  await purchaseInput("Reason", "Browser fixture capital");
  await pricingButton("Record Event", ".purchase-page");
  await until("document.querySelector('.purchase-page')?.innerText.includes('Browser fixture capital')");
  await until("Boolean(document.querySelector('.purchase-page table button:enabled'))");
  await evaluate("Array.from(document.querySelectorAll('.purchase-page table tr')).find(row => row.innerText.includes('Test Cash Register')).querySelector('button').click()");
  await until("document.querySelector('.purchase-page')?.innerText.includes('Ledger history')");
  console.log("Browser Funds Management checks passed for owner access, capital and account history.");
  await click('.sidebar a[href="/financial-reports"]');
  await until("Boolean(document.querySelector('.financial-cards'))");
  await until("Array.from(document.querySelectorAll('.purchase-page button:enabled')).some(button => button.textContent === 'View Reconciliation')");
  await pricingButton("View Reconciliation", ".financial-controls");
  await until("document.querySelector('.financial-document h2')?.textContent === 'Financial Reconciliation'");
  assert.ok(await evaluate("document.querySelector('.financial-document').innerText.includes('Inventory carrying value')"));
  await verifyPrint(".financial-document");
  const exportResponse = await authenticatedFetch(backend+"/financial-reports/balance-sheet?export=csv");
  assert.equal(exportResponse.status,200);
  assert.ok((await exportResponse.text()).includes("Assets less liabilities and equity"));
  console.log("Browser financial report checks passed for overview, reconciliation, print and authenticated CSV export.");
  await click('.sidebar a[href="/expenses"]');
  await until("Boolean(document.querySelector('.purchase-page form select:enabled'))");
  await purchaseInput("Expense category","1");
  await purchaseInput("Amount (PKR)","15.25");
  await purchaseInput("Description","Browser fixture expense");
  await purchaseInput("Paying account",await evaluate("Array.from(document.querySelectorAll('.purchase-page select option')).find(o=>o.textContent.startsWith('Test Cash Register')).value"));
  await pricingButton("Save Expense",".purchase-page");
  await until("document.querySelector('.purchase-page').innerText.includes('recorded.')");
  await until("Array.from(document.querySelectorAll('.purchase-page button:enabled')).some(button => button.textContent === 'Expense History')");
  await pricingButton("Expense History",".purchase-page");
  await until("document.querySelector('.purchase-page tbody')?.innerText.includes('Browser fixture expense')");
  const expenseCsv=await authenticatedFetch(backend+"/expenses?export=csv");
  assert.equal(expenseCsv.status,200);
  assert.ok((await expenseCsv.text()).includes("15.25"));
  console.log("Browser expense checks passed for cash entry, expense history and authorized CSV.");
  await click('.sidebar a[href="/payroll"]');
  await until("document.querySelector('.purchase-page')?.innerText.includes('Inventory Validation Test Branch')");
  await until("Array.from(document.querySelectorAll('.purchase-page button:enabled')).some(button=>button.textContent==='Add Employee Profile')");
  await pricingButton("Add Employee Profile",".purchase-page");
  await purchaseInput("Full name","Browser payroll worker");
  await purchaseInput("Joining date",await evaluate("document.querySelector('.purchase-page label input[type=date]').value || new Date().toISOString().slice(0,10)"));
  await purchaseInput("Reason","Isolated browser payroll fixture");
  await pricingButton("Save",".purchase-page form");
  await until("document.querySelector('.purchase-page').innerText.includes('Browser payroll worker')");
  console.log("Browser payroll checks passed for authorized employee profile entry and the attendance and salary history page.");
  await click('.sidebar a[href="/closing"]');
  await until("Boolean(document.querySelector('.purchase-page button.primary-btn:enabled')) && document.querySelector('.purchase-page').innerText.includes('Test Cash Register')");
  await pricingButton("Open Register",".purchase-page");
  await purchaseInput("Verified opening cash (PKR)","120");
  await purchaseInput("Reason","Isolated browser register opening");
  await evaluate("Array.from(document.querySelectorAll('.purchase-page label')).find(label=>label.innerText.includes('I verified opening cash')).querySelector('input').click()");
  await pricingButton("Save",".purchase-page form");
  await until("Array.from(document.querySelectorAll('.purchase-page button:enabled')).some(button=>button.textContent==='Submit Count')");
  await pricingButton("Submit Count",".purchase-page");
  await purchaseInput("Actual (PKR)","120");
  await purchaseInput("Reason","Isolated browser physical count");
  await pricingButton("Save",".purchase-page form");
  await until("document.querySelector('.financial-document').innerText.includes('Actual counted cash')");
  await verifyPrint(".financial-document");
  console.log("Browser closing checks passed for verified opening, actual count, closing status and print.");
  await click('.sidebar a[href="/customers"]');
  await pricingButton("New Customer",".purchase-page");
  await purchaseInput("Full name / نام","Browser Udhaar Customer");
  await purchaseInput("Contact number / فون","03009876543");
  await purchaseInput("Credit limit (PKR)","1000");
  await purchaseInput("Reason / وجہ","Isolated browser credit fixture");
  await pricingButton("Save",".purchase-page form");
  await until("document.querySelector('.financial-document')?.innerText.includes('Browser Udhaar Customer')");
  await click('.sidebar a[href="/sales"]');
  await until("Boolean(document.activeElement?.closest('.pos-workspace'))");
  await send("Input.insertText",{text:"1001"});
  await send("Input.dispatchKeyEvent",{type:"keyDown",key:"Enter",code:"Enter",windowsVirtualKeyCode:13});
  await send("Input.dispatchKeyEvent",{type:"keyUp",key:"Enter",code:"Enter",windowsVirtualKeyCode:13});
  await until("Boolean(document.querySelector('input[aria-label=\"Quantity for Wheat\"]'))");
  await pricingInput('input[aria-label="Quantity for Wheat"]',"1");
  await click('.pos-payment input[type="checkbox"]');
  await until("Array.from(document.querySelectorAll('.pos-payment select option')).some(o=>o.textContent.includes('Browser Udhaar Customer'))");
  const customer = await evaluate("Array.from(document.querySelectorAll('.pos-payment select option')).find(o=>o.textContent.includes('Browser Udhaar Customer')).value");
  await evaluate(`(() => {
    const option=Array.from(document.querySelectorAll(".pos-payment select option")).find(o=>o.textContent.includes("Browser Udhaar Customer"));
    const select=option.closest("select");
    select.value=${JSON.stringify(customer)};
    select.dispatchEvent(new Event("change",{bubbles:true}));
  })()`);
  await pricingButton("Complete Sale",".pos-payment");
  await until("document.querySelector('.pos-receipt')?.innerText.includes('ON CREDIT')");
  await click('.sidebar a[href="/customers"]');
  await pricingButton("Browser Udhaar Customer",".purchase-page table");
  await until("document.querySelector('.financial-document')?.innerText.includes('SALE')");
  await verifyPrint(".financial-document");
  const creditStatement=await authenticatedFetch(backend+`/udhaar/customers/${customer}/statement?export=csv`);
  assert.equal(creditStatement.status,200);
  assert.match(await creditStatement.text(),/SALE/);
  await pricingButton("Record Repayment",".purchase-page");
  const wallet=await evaluate("Array.from(document.querySelectorAll('.purchase-page select option')).find(o=>o.textContent.includes('Test JazzCash')).value");
  await purchaseInput("Receiving account",wallet);
  await purchaseInput("Amount received (PKR)","10");
  await purchaseInput("Digital transaction reference","BROWSER-UDHAAR-COLLECTION");
  await purchaseInput("Reason / وجہ","Isolated browser wallet repayment");
  await pricingButton("Save",".purchase-page form");
  await pricingButton("Verify receipt",".purchase-page");
  await purchaseInput("Reason / وجہ","Matched the isolated wallet transaction");
  await pricingButton("Save",".purchase-page form");
  await until("document.querySelector('.financial-document')?.innerText.includes('REPAYMENT')");
  console.log("Browser Udhaar checks passed for customer creation, POS credit, statement, export and digital repayment.");
  await click('.sidebar a[href="/"]');
  await until("document.querySelector('.owner-dashboard')?.innerText.includes('Recognized sales revenue')");
  await purchaseInput("Branch", "all");
  await purchaseInput("Period", "today");
  await pricingButton("Apply filters", ".owner-dashboard form");
  await until("document.querySelector('.owner-period')?.innerText.includes('Inventory Private Test Branch')");
  await until("document.querySelectorAll('.owner-dashboard .recharts-surface').length >= 2");
  assert.ok(await evaluate(`['Owner Attention Center','Reporting center','Inventory analytics','Payroll analytics','Production analytics']
    .every(title => [...document.querySelectorAll('.owner-dashboard h2')].some(heading => heading.textContent.includes(title)))`));
  for (const width of [390, 820, 1440]) {
    await send("Emulation.setDeviceMetricsOverride", {width,height:900,deviceScaleFactor:1,mobile:false});
    await until("document.documentElement.scrollWidth <= document.documentElement.clientWidth + 1");
  }
  await send("Emulation.setDeviceMetricsOverride", {width:390,height:820,deviceScaleFactor:1,mobile:false});
  await purchaseInput("Group trend", "monthly");
  await purchaseInput("Rank by", "gross_profit");
  await until("document.querySelector('.owner-sales-detail tbody')?.innerText.includes('Wheat')");
  const summaryResponse = await authenticatedFetch(backend + "/owner-dashboard?consolidated=true&period=today");
  assert.equal(summaryResponse.status, 200);
  const ownerSummary = await summaryResponse.json();
  const ownerCsv = await authenticatedFetch(backend + `/owner-dashboard?consolidated=true&period=custom&start=${ownerSummary.start}&end=${ownerSummary.end}&export=csv`);
  assert.equal(ownerCsv.status, 200);
  assert.match(await ownerCsv.text(), /Branch performance[\s\S]*Inventory Private Test Branch[\s\S]*Operational analytics[\s\S]*Merchandise by product/);
  const timings = [];
  for (let index = 0; index < 10; index++) {
    const start = performance.now();
    const response = await authenticatedFetch(backend + "/owner-dashboard?consolidated=true&period=today");
    assert.equal(response.status,200);
    await response.arrayBuffer();
    timings.push(performance.now() - start);
  }
  timings.sort((left,right) => left - right);
  console.log(`Owner dashboard local fixture requests (n=10) median ${((timings[4]+timings[5])/2).toFixed(1)} ms, max ${timings[9].toFixed(1)} ms`);
  await click('.owner-dashboard a[href*="report=balance-sheet"]');
  await until("document.querySelector('.financial-document h2')?.innerText === 'Balance Sheet'");
  await until("document.querySelector('.financial-document')?.innerText.includes('Inventory Private Test Branch')");
  console.log("Browser owner dashboard checks passed for consolidated charts, responsive layouts, report links, analytics and matching CSV export.");
  await click('.sidebar a[href="/branch-transfers"]');
  await pricingButton("New transfer / نئی منتقلی", ".branch-transfers");
  await purchaseInput("Receiving branch", "PWD");
  const transferProduct=await evaluate("[...document.querySelectorAll('.transfer-lines option')].find(o=>o.textContent==='Wheat').value");
  await purchaseInput("Product", transferProduct);
  await purchaseInput("Quantity", "1");
  await purchaseInput("Reason or discrepancy explanation", "Isolated dispatch regression");
  await pricingButton("Save", ".branch-transfers form");
  for (const label of ["Submit for approval", "Approve", "Dispatch"]) {
    await pricingButton(label, ".branch-transfers");
    await purchaseInput("Reason or discrepancy explanation", "Isolated transfer workflow");
    await pricingButton("Save", ".branch-transfers form");
  }
  await until("document.querySelector('.transfer-print')?.innerText.includes('Dispatched')");
  await verifyPrint(".transfer-print");
  const transferExport=await authenticatedFetch(backend+"/branch-transfers?export=csv&branch_filter=PF");
  assert.equal(transferExport.status,200);
  assert.match(await transferExport.text(), /DISPATCH/);
  console.log("Browser branch transfer checks passed for draft, approval, dispatch, printable slips and branch CSV.");
  await click('.sidebar a[href="/synchronization"]');
  await until("document.querySelector('.purchase-page')?.innerText.includes('Local SQLite available')");
  await until("document.querySelector('.purchase-page')?.innerText.includes('No acknowledgments')");
  const syncStatus = await authenticatedFetch(backend + "/synchronization/status");
  assert.equal(syncStatus.status,200);
  const sync = await syncStatus.json();
  assert.equal(sync.schema_version,23);
  assert.equal(sync.demo,true);
  assert.equal(sync.transport,"NOT_CONFIGURED");
  assert.ok(sync.branches.some(branch => branch.events.PENDING > 0));
  assert.ok(sync.branches.every(branch => branch.last_successful_sync === null));
  console.log("Browser synchronization checks passed for local identities, pending changes and accurate offline status.");
  await click('.sidebar a[href="/employees"]');
  await until("document.querySelector('.employee-management')?.innerText.includes('Test Owner')");
  await click(".employee-management > .employee-form button");
  await until("document.querySelector('.inv-movement-list')?.textContent.includes('PRICE CHANGED')");
  await evaluate("[...document.querySelectorAll('.navbar button')].find(button => button.textContent === 'Sign out').click()");
  await until("Boolean(document.querySelector('.employee-login'))");
  console.log("Browser verified branded sign-in, owner employee management and audit, and sign-out.");
} finally {
  socket.close();
}

