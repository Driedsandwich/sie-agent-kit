// Run the desk's inline script with a minimal DOM, as in tests/surface/viewer_check.js.
const assert = require("node:assert/strict");
const fs = require("node:fs");
const vm = require("node:vm");

class Element {
  constructor(text = "") { this.textContent = text; this.children = []; this.style = {}; }
  appendChild(child) { this.children.push(child); }
  replaceChildren() { this.children = []; }
  setAttribute() {}
  addEventListener(name, fn) { this[name] = fn; }
  get firstChild() { return this.children[0] || new Element(); }
  text() { return this.textContent + this.children.map(c => c.text()).join(""); }
}

const html = fs.readFileSync("viewer/t1_desk.html", "utf8");
const elements = {};
const document = {
  getElementById: id => elements[id] ??= new Element(),
  createElement: () => new Element(),
  createTextNode: text => new Element(text),
};
const location = {hash: ""};
const window = new Element();
const embedded = html.match(/<script id="summary" type="application\/json">([\s\S]*?)<\/script>/)[1];
document.getElementById("summary").textContent = embedded;
vm.runInNewContext(html.match(/<script>([\s\S]*?)<\/script>/)[1], {document, location, window, Node: Element});
const run = JSON.parse(embedded);
const good = run.cases[0];
assert.ok(elements.main.text().includes(good.outbound.text));

async function exercise() {
  if (process.argv[2] === "skipped") {
    const layer = good.guard.layers.find(l => l.name === "sie_guard_model");
    Object.assign(layer, {ran: false, verdict: "pass", detail: "offline"});
    await elements.file.change({target: {files: [{name: "demo.json", text: async () => JSON.stringify(run)}]}});
    assert.match(elements.main.text(), /sie guard modelskipped/);
    return;
  }
  const failed = {case_id: "broken", input: {form: "voice", language_hint: "en"},
                  error: {type: "SIEError", message: "transcription failed"}};
  run.cases[1] = failed;
  run.totals.errors = 1;
  const file = {name: "run_summary.json", text: async () => JSON.stringify(run)};
  await elements.file.change({target: {files: [file]}});
  assert.match(elements.filestatus.text(), /Loaded/);
  assert.equal(elements.queue.children.length, run.cases.length);
  location.hash = "#case=broken";
  window.hashchange();
  assert.match(elements.main.text(), /SIEError.*transcription failed/);
  assert.match(elements.main.text(), /This run/);
  assert.doesNotMatch(elements.main.text(), /undefined|ready to send/);
  location.hash = "#case=" + good.case_id;
  window.hashchange();
  assert.ok(elements.main.text().includes(good.outbound.text));
}

exercise().catch(error => { console.error(error); process.exitCode = 1; });
