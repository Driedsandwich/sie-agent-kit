// Execute the actual inline script against a minimal DOM; no packages/network.
const assert = require("node:assert/strict");
const fs = require("node:fs");
const vm = require("node:vm");
class Element {
  constructor() { this.children = []; this.textContent = ""; this.value = ""; this.listeners = {}; }
  appendChild(child) { this.children.push(child); }
  replaceChildren(...children) { this.children = children; }
  addEventListener(name, fn) { this.listeners[name] = fn; }
}
const elements = Object.fromEntries(["file", "status", "run", "events", "totals"].map(id => [id, new Element()]));
const document = {getElementById: id => elements[id], createElement: () => new Element()};
function Option(label, value) { this.textContent = label; this.value = value; }
const source = fs.readFileSync("viewer/index.html", "utf8").match(/<script>([\s\S]*?)<\/script>/)[1];
vm.runInNewContext(source, {document, Option});
const cells = row => row.children.map(cell => cell.textContent);
async function load(text) {
  elements.run.value = "";
  await elements.file.listeners.change({target: {files: [{name: "trace.jsonl", text: async () => text}]}});
}
async function main() {
  const first = {run_id: "r", step: 0, kind: "tool_call", task: "<img src=x onerror=alert(1)>",
    chosen: "", confidence: 0, escalated: false, latency_ms: 2, cost_usd: 0, extra: {cost_unknown: true}};
  const second = {run_id: "r", step: 1, kind: "large_model", task: "choose", escalated: true,
    latency_ms: 3, cost_usd: 0.2};
  const third = {...second, run_id: "other", step: 0};
  await load("\uFEFF" + [first, second, third].map(e => JSON.stringify(e)).join("\r\n") + "\n\n");
  assert.equal(elements.events.children.length, 3);
  assert.equal(elements.totals.children.length, 2);
  assert.deepEqual(cells(elements.totals.children[0]), ["r", "2", "1", "1", "5.000", "0.200000 (known subtotal)", "1"]);
  assert.equal(cells(elements.events.children[0])[3], first.task);
  assert.equal(cells(elements.events.children[0])[6], "0");
  assert.equal(cells(elements.events.children[0])[10], "unknown");
  elements.run.value = "other";
  elements.run.listeners.change();
  assert.equal(elements.events.children.length, 1);
  await load('{"run_id":"r"}\n');
  assert.match(elements.status.textContent, /Line 1: expected a trace event/);
  assert.equal(elements.events.children.length, 0);
  await load(JSON.stringify(first) + "\n{bad}");
  assert.match(elements.status.textContent, /Line 2: invalid JSON/);
  assert.equal(elements.events.children.length, 0);
  await load(JSON.stringify({...first, latency_ms: "bad"}));
  assert.match(elements.status.textContent, /invalid latency_ms/);
  await load("");
  assert.match(elements.status.textContent, /0 events/);
}
main().catch(error => { console.error(error); process.exitCode = 1; });
