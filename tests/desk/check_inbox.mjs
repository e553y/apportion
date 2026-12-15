import assert from "node:assert/strict";
import { writeFileSync } from "node:fs";
import { join } from "node:path";

const [port, url, artifacts] = process.argv.slice(2);
assert.equal(url, "http://127.0.0.1:6791/inbox");
assert.match(port, /^\d+$/);
const targets = await (await fetch(`http://127.0.0.1:${port}/json/list`)).json();
const ws = new WebSocket(targets.find(target => target.type === "page").webSocketDebuggerUrl);
await new Promise((resolve, reject) => {
  ws.addEventListener("open", resolve, { once: true });
  ws.addEventListener("error", reject, { once: true });
});
const responses = new Map();
let sequence = 0;
ws.addEventListener("message", event => {
  const response = JSON.parse(event.data);
  const handler = responses.get(response.id);
  if (handler) {
    responses.delete(response.id);
    if (response.error) handler.reject(Error(response.error.message));
    else handler.resolve(response.result);
  }
});
function cdp(method, params = {}) {
  const id = ++sequence;
  return new Promise((resolve, reject) => {
    responses.set(id, { resolve, reject });
    ws.send(JSON.stringify({ id, method, params }));
  });
}
async function evaluate(expression) {
  const response = await cdp("Runtime.evaluate", { expression, returnByValue: true, awaitPromise: true });
  if (response.exceptionDetails) throw Error(response.result.description);
  return response.result.value;
}
const pause = ms => new Promise(resolve => setTimeout(resolve, ms));
async function poll(expression) {
  for (let count = 0; count < 50; count++) {
    const result = await evaluate(expression);
    if (result) return result;
    await pause(200);
  }
  throw Error(`Timed out waiting for: ${expression}`);
}
const items = '[data-testid="inbox-item"]';
const stats = `(() => {
  const items = Array.from(document.querySelectorAll('${items}'));
  return {
    width: innerWidth,
    scrollWidth: document.documentElement.scrollWidth,
    count: items.length,
    expanded: items.filter(node => node.dataset.expanded === 'true').length,
    forms: document.querySelectorAll('[data-testid="ask-user-question-form"]').length,
    approve: items.some(node => [...node.querySelectorAll('button')].some(button => button.textContent.trim() === 'Approve')),
    height: Math.max(...[...document.querySelectorAll('*')].map(node => node.scrollHeight)),
  };
})()`;

try {
  for (const [name, width, height, mobile] of [
    ["desktop", 1280, 900, false],
    ["phone", 390, 844, true],
  ]) {
    const metrics = { width, height, mobile, deviceScaleFactor: 1 };
    await cdp("Emulation.setDeviceMetricsOverride", metrics);
    await cdp("Page.navigate", { url });
    await poll(`document.querySelectorAll('${items}').length === 4`);
    await evaluate(`[...document.querySelectorAll('${items}[data-expanded="false"] button[aria-expanded]')].forEach(button => button.click())`);
    await poll(`(${stats}).forms === 3 && (${stats}).approve`);
    const sampled = await evaluate(stats);
    assert.equal(sampled.count, 4);
    assert.equal(sampled.width, width);
    assert.equal(sampled.scrollWidth, width);
    console.log(JSON.stringify({ name, ...sampled }));
    await cdp("Emulation.setDeviceMetricsOverride", { ...metrics, height: Math.max(height, sampled.height + 40) });
    await pause(250);
    const shot = await cdp("Page.captureScreenshot", { format: "png" });
    writeFileSync(join(artifacts, `inbox-${name}.png`), Buffer.from(shot.data, "base64"));
  }
  const textProbe = await evaluate(`(async () => {
    const item = [...document.querySelectorAll('${items}')].find(node => node.innerText.includes('/QTEXT'));
    const form = item?.querySelector('[data-testid="ask-user-question-form"]');
    const row = form?.querySelector('[data-testid="ask-user-question-custom-input"]');
    const submit = form?.querySelector('[data-testid="ask-user-question-submit"]');
    if (!row || !submit?.disabled || row.getBoundingClientRect().width <= 0) throw Error('Expected visible text row and disabled Submit');
    const setter = Object.getOwnPropertyDescriptor(HTMLTextAreaElement.prototype, 'value').set;
    setter.call(row, 'Scratch answer — café');
    row.dispatchEvent(new Event('input', { bubbles: true }));
    await new Promise(resolve => setTimeout(resolve, 300));
    if (submit.disabled) throw Error('Submit stayed disabled after typing');
    submit.click();
    return { textRowVisible: true, typingEnabledSubmit: true };
  })()`);
  console.log(JSON.stringify(textProbe));
} finally {
  ws.close();
}
