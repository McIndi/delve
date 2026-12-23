// Checks that the explore view shows result and table text as text.
// Run with: npm test   (needs the dev dependencies, including jsdom)
const test = require("node:test");
const assert = require("node:assert");
const fs = require("node:fs");
const path = require("node:path");
const { JSDOM } = require("jsdom");

const PROBE = "<b data-probe=1>X</b>";

const HTML =
  "<div id='report'></div><div id='saved_queries'></div><form id='queryForm'><div>" +
  "<textarea id='id_text'></textarea><input id='id_name'><input id='id__save'></div></form>";

// jQuery and DataTables bind to the first window they see, so use one window
// for the whole file and reset its body for each test.
let dom;
const modules = {};

function loadExplore() {
  if (!dom) {
    dom = new JSDOM("<!DOCTYPE html><html><body></body></html>", { url: "http://localhost/" });
    global.window = dom.window;
    global.document = dom.window.document;
    global.navigator = dom.window.navigator;
    global.localStorage = dom.window.localStorage;
    for (const k of Object.getOwnPropertyNames(dom.window)) {
      if (!(k in global)) global[k] = dom.window[k];
    }
    global.fetch = () => new Promise(() => {}); // init() requests never finish
    dom.window.fetch = global.fetch;
  }
  dom.window.document.body.innerHTML = HTML;

  const $ = require("jquery");
  const stubs = {
    "../scss/fl-base.scss": {},
    bootstrap: {},
    "chart.js/auto": function Chart() {},
    "chartjs-adapter-moment": {},
    jszip: {},
  };
  const req = (name) => {
    if (name in stubs) return stubs[name];
    if (!(name in modules)) modules[name] = require(name);
    return modules[name];
  };

  let src = fs.readFileSync(path.join(__dirname, "..", "js", "fl-explore.js"), "utf8");
  src = src
    .replace(/^import\s+\*\s+as\s+(\w+)\s+from\s+['"]([^'"]+)['"];?/gm, "const $1 = req('$2');")
    .replace(/^import\s+([\w$]+)\s+from\s+['"]([^'"]+)['"];?/gm, "const $1 = req('$2');")
    .replace(/^import\s+['"]([^'"]+)['"];?/gm, "try { req('$1'); } catch (e) {}")
    .replace(/^export \{[^}]*\};?/m, "")
    .replace(/DataTable\.Buttons\.jszip\(JSZip\);/, "")
    .replace(/^require\(.*$/gm, "")
    .replace(/\$\( document \)\.ready\([\s\S]*$/, "return { application };");
  const { application } = new Function("req", src)(req);
  return { application, $, window: dom.window, DataTable: req("datatables.net-bs5") };
}

function assertNoProbeElement(root) {
  assert.strictEqual(root.querySelectorAll("[data-probe]").length, 0, "probe became an element");
  assert.strictEqual(root.querySelectorAll("b").length, 0);
  assert.ok(root.textContent.includes(PROBE), "probe text is missing: " + root.textContent);
}

test("string, list of values and list of lists show text", async () => {
  const { application, window } = loadExplore();
  const report = window.document.getElementById("report");
  for (const data of [PROBE, [PROBE, "ok"], [[PROBE, "ok"]]]) {
    application.data = data;
    await application.redrawResult();
    assertNoProbeElement(report);
  }
});

test("generic table escapes cells and column titles without double escaping", async () => {
  const { application, window } = loadExplore();
  const report = window.document.getElementById("report");
  application.data = [{ [PROBE]: PROBE, plain: "a < b & c" }];
  await application.redrawResult();
  assertNoProbeElement(report);
  const cells = Array.from(report.querySelectorAll("tbody td")).map((td) => td.textContent);
  assert.ok(cells.includes('"a < b & c"'), "cell shows the text once-escaped: " + cells);
});

test("saved query table escapes cells and load_query round-trips newlines", async () => {
  const { application, $, window } = loadExplore();
  const row = { id: 1, name: PROBE, text: PROBE + "\nsecond line", load_button: "<a class='btn load-query'>Load</a>", delete_button: "" };
  const response = { json: async () => ({ results: [row] }) };
  await application.update_saved_queries(response);
  const container = window.document.getElementById("saved_queries");
  assert.strictEqual(container.querySelectorAll("[data-probe]").length, 0);
  assert.ok(container.querySelector("tbody td").textContent.includes(PROBE));
  assert.ok(container.querySelector("tbody br"), "newline shown as a line break");

  const link = container.querySelector(".load-query");
  await application.load_query({ preventDefault() {}, target: link });
  assert.strictEqual($("form#queryForm > div > textarea#id_text").val(), PROBE + "\nsecond line");
});

test("local context, file upload and search command tables show text", async () => {
  const { application, window } = loadExplore();
  const doc = window.document;
  for (const id of ["local_contexts", "file_uploads", "search_commands"]) {
    doc.body.insertAdjacentHTML("beforeend", `<div id='${id}'></div>`);
  }
  const reply = (body) => ({ json: async () => body });
  await application.update_local_contexts(
    reply({ results: [{ id: 2, name: PROBE, context: { k: PROBE } }] }),
  );
  await application.update_file_uploads(reply({ results: [{ id: 3, title: PROBE }] }));
  await application.update_search_commands(reply([{ name: PROBE, help: PROBE + "\nmore" }]));
  for (const id of ["local_contexts", "file_uploads", "search_commands"]) {
    const el = doc.getElementById(id);
    assert.strictEqual(el.querySelectorAll("[data-probe]").length, 0, id);
    assert.ok(el.textContent.includes("data-probe=1"), id + " lost its text");
  }
});

test("explicit table path shows titles and cells as text, exactly as returned", async () => {
  const { application, window } = loadExplore();
  const report = window.document.getElementById("report");
  // Cells arrive as the server table command returns them: raw JSON text.
  const structured = JSON.stringify({ note: "&amp;lt; and &lt;", n: 1 });
  application.data = {
    visualization: "table",
    columns: [{ title: PROBE }, { title: "plain" }, { title: "structured" }],
    data: [[JSON.stringify(PROBE), JSON.stringify("a & b"), structured]],
  };
  await application.redrawResult();
  assert.strictEqual(report.querySelectorAll("[data-probe]").length, 0);
  assert.ok(report.querySelector("thead").textContent.includes(PROBE));
  const cells = Array.from(report.querySelectorAll("tbody td")).map((td) => td.textContent);
  assert.deepStrictEqual(cells, ['"' + PROBE + '"', '"a & b"', structured]);
});
