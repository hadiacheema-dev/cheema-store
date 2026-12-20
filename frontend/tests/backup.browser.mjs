import assert from "node:assert/strict";
import {setTimeout as delay} from "node:timers/promises";

const frontend = process.env.BACKUP_BROWSER_FRONTEND ?? "http://127.0.0.1:5173";
const backend = process.env.BACKUP_BROWSER_BACKEND ?? "http://127.0.0.1:8000";
const debugPort = process.env.BACKUP_BROWSER_PORT ?? "9339";
const mode = await fetch(`${backend}/system/mode`).then(response => response.json());
assert.equal(mode.demo_mode, true, "Browser writes require an isolated demo fixture");

const targetResponse = await fetch(`http://127.0.0.1:${debugPort}/json/new?${encodeURIComponent(frontend)}`, {
  method: "PUT",
});
assert.equal(targetResponse.status, 200);
const target = await targetResponse.json();
const socket = new WebSocket(target.webSocketDebuggerUrl);
await new Promise((resolve, reject) => {
  socket.addEventListener("open", resolve, {once: true});
  socket.addEventListener("error", reject, {once: true});
});

let sequence = 0;
const pending = new Map();
function send(method, params = {}) {
  return new Promise((resolve, reject) => {
    const id = ++sequence;
    const timeout = setTimeout(() => {
      pending.delete(id);
      reject(new Error(`${method} timed out`));
    }, 10000);
    pending.set(id, {resolve, reject, timeout});
    socket.send(JSON.stringify({method, params, id}));
  });
}

socket.addEventListener("message", ({data}) => {
  const reply = JSON.parse(data);
  const request = pending.get(reply.id);
  if (!request) return;
  pending.delete(reply.id);
  clearTimeout(request.timeout);
  if (reply.error) request.reject(new Error(reply.error.message));
  else request.resolve(reply.result);
});

async function evaluate(expression) {
  const result = await send("Runtime.evaluate", {expression, returnByValue: true});
  if (result.exceptionDetails) throw new Error(result.exceptionDetails.exception?.description);
  return result.result.value;
}

async function until(expression) {
  for (let attempt = 0; attempt < 100; attempt++) {
    if (await evaluate(expression)) return;
    await delay(100);
  }
  throw new Error(`Browser condition timed out: ${expression}`);
}

async function fill(selector, value) {
  await evaluate(`(() => {
    const input = document.querySelector(${JSON.stringify(selector)});
    Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, "value").set.call(input, ${JSON.stringify(value)});
    input.dispatchEvent(new Event("input", {bubbles: true}));
  })()`);
}

try {
  await send("Page.enable");
  await send("Emulation.setDeviceMetricsOverride", {width: 390, height: 820, deviceScaleFactor: 1, mobile: false});
  await send("Page.navigate", {url: `${frontend}/backup-recovery`});
  await until("Boolean(document.querySelector('.employee-login'))");
  await fill('.employee-login [name="username"]', "test.owner");
  await fill('.employee-login [name="password"]', "IsolatedFixtureOnly-8!");
  await evaluate('document.querySelector(".employee-login button[type=submit], .employee-login button.primary-btn").click()');
  await until("document.querySelector('#backup-title')?.innerText === 'Backup and Recovery'");
  await until("document.querySelector('.training-indicator')?.textContent === 'Training environment — sample data'");
  await until("Boolean(document.querySelector('#backup-encryption-title'))");
  const createButtonEnabled = "document.querySelector('.backup-heading .primary-btn')?.disabled === false";
  if (!(await evaluate(createButtonEnabled))) {
    const keyForm = "document.querySelector('#backup-encryption-title').parentElement";
    const keyFormSelector = '.backup-settings[aria-labelledby="backup-encryption-title"]';
    await fill(`${keyFormSelector} input[autocomplete="username"]`, "test.owner");
    await fill(`${keyFormSelector} input[autocomplete="current-password"]`, "IsolatedFixtureOnly-8!");
    await evaluate(`${keyForm}.querySelector('form button[type=submit]').click()`);
    await until("Boolean(document.querySelector('[aria-label=\"One-time backup recovery key\"]'))");
    const key = await evaluate('document.querySelector("[aria-label=\\"One-time backup recovery key\\"]").innerText');
    assert.match(key, /^[a-f0-9]{64}$/);
    await fill(`${keyFormSelector} input[autocomplete="off"]`, key);
    await evaluate(`${keyForm}.querySelector('form button[type=submit]').click()`);
  }
  await until("document.querySelector('.backup-heading .primary-btn')?.disabled === false");
  await evaluate('document.querySelector(".backup-heading .primary-btn").click()');
  await until("Array.from(document.querySelectorAll('[role=status]')).some(node => node.innerText.includes('Encrypted backup verified'))");
  for (const width of [390, 768, 1280]) {
    await send("Emulation.setDeviceMetricsOverride", {width,height:820,deviceScaleFactor:1,mobile:false});
    await until("document.documentElement.scrollWidth <= document.documentElement.clientWidth + 1");
  }
  const wording = await evaluate("document.querySelector('.backup-page').innerText");
  assert.doesNotMatch(wording, /\bdemo\b/i);
  await evaluate("document.querySelector('.sidebar a[href=\"/financial-reports\"]').click()");
  await until("Boolean(document.querySelector('.financial-document'))");
  await send("Emulation.setEmulatedMedia", {media: "print"});
  try {
    await until("document.querySelector('.financial-document')?.getClientRects().length > 0");
    await until("document.querySelector('.training-indicator')?.getClientRects().length > 0");
  } finally {
    await send("Emulation.setEmulatedMedia", {media: ""});
  }
  console.log("Financial report print layout includes the training indicator.");
  console.log("Backup browser regression passed: owner key setup, encrypted backup, training labels, and responsive layout.");
} finally {
  socket.close();
}
