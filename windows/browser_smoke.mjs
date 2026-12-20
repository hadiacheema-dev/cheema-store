import assert from "node:assert/strict";
import { writeFile } from "node:fs/promises";
import { join } from "node:path";
import { setTimeout as delay } from "node:timers/promises";

const [base, port, username, password] = process.argv.slice(2);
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
try {
  await send("Emulation.setDeviceMetricsOverride", {width: 1366, height: 900, deviceScaleFactor: 1, mobile: false});
  await send("Page.navigate", { url: base + "/inventory" });
  await waitFor("Boolean(document.querySelector('.employee-login'))");
  assert.equal(await evaluate("document.title"), "Cheema Atta Chakki & Store");
  for (const [name, value] of [["username", username], ["password", password]]) {
    await evaluate(`(() => {
      const input = document.querySelector('.employee-login [name=${name}]');
      Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, "value").set.call(input, ${JSON.stringify(value)});
      input.dispatchEvent(new Event("input", { bubbles: true }));
    })()`);
  }
  await evaluate("document.querySelector('.employee-login button.primary-btn').click()");
  await waitFor("Boolean(document.querySelector('#inventory-title'))");
  await evaluate("document.querySelector('.sidebar a[href=\"/sales\"]').click()");
  await waitFor("Boolean(document.querySelector('.pos-page h1'))");
  await send("Page.reload", {});
  await waitFor("Boolean(document.querySelector('.pos-page h1'))");
  assert.equal(await evaluate("Boolean(document.querySelector('.training-indicator'))"), false);
  if (process.env.CHEEMA_FIXTURE_SHOTS) {
    const capture = async name => {
      await delay(750);
      const {data} = await send("Page.captureScreenshot", {format:"png"});
      await writeFile(join(process.env.CHEEMA_FIXTURE_SHOTS, name + ".png"), Buffer.from(data, "base64"));
    };
    await capture("counter");
    await send("Page.navigate", {url: base + "/chakki"});
    await waitFor("Boolean(document.querySelector('.chakki-register'))");
    await capture("mill");
    await send("Page.navigate", {url: base + "/business-setup"});
    await waitFor("Boolean(document.querySelector('.su-hero'))");
  }
  if (await evaluate(`Boolean(document.querySelector('.sidebar a[href="/hardware"]'))`)) {
    await evaluate(`document.querySelector('.sidebar a[href="/hardware"]').click()`);
    await waitFor("Boolean(document.querySelector('.hardware-page'))");
    await evaluate(`(() => {
      const input = document.querySelector('[aria-labelledby="hardware-diagnostics-title"] input');
      Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, "value").set.call(input, "000123");
      input.dispatchEvent(new Event("input", { bubbles: true }));
      input.focus();
    })()`);
    await send("Input.dispatchKeyEvent", { type: "keyDown", key: "Enter", code: "Enter", windowsVirtualKeyCode: 13 });
    await send("Input.dispatchKeyEvent", { type: "keyUp", key: "Enter", code: "Enter", windowsVirtualKeyCode: 13 });
    await waitFor("document.querySelector('.hardware-page [role=status] code')?.textContent === '000123'");
    assert.ok(await evaluate("document.querySelector('.hardware-receipt').innerText.includes('PREVIEW ONLY')"));
    await send("Emulation.setEmulatedMedia", { media: "print" });
    assert.ok(await evaluate("document.querySelector('.hardware-receipt').getClientRects().length > 0"));
    await send("Emulation.setEmulatedMedia", { media: "" });
    console.log("Edge verified simulated leading-zero scan and receipt preview.");
  }
  console.log("Edge passed production sign-in, inventory, POS and direct-route reload.");
} finally {
  socket.close();
}

