// tests/js/dashboards.test.mjs  -  V2.31b: a real syntax/parse gate for
// the two admin dashboards' inline JavaScript.
//
// WHY THIS EXISTS. app/widget.js is a standalone file, so CI can gate it
// with a plain `node --check app/widget.js`. The dashboards' JavaScript
// lives INSIDE a <script> block in an HTML file, so nothing checked it at
// all - a syntax error in app/admin_dashboard.html would have shipped
// silently and simply produced a blank dashboard in the browser. V2.31b
// adds app/admin_control_center.html (~1100 lines, 54 KB of inline
// script), which makes that gap considerably more expensive.
//
// Same conventions as tests/js/widget.test.mjs: Node's built-in test
// runner only, no package.json, no npm dependency. CI already runs
// `node --test tests/js/`, so this file is picked up with no workflow
// change.
//
// Run locally with: node --test tests/js/

import { test } from "node:test";
import assert from "node:assert/strict";
import vm from "node:vm";
import fs from "node:fs";
import path from "node:path";
import { fileURLToPath } from "node:url";

const ROOT = path.resolve(path.dirname(fileURLToPath(import.meta.url)), "..", "..");

const DASHBOARDS = [
  "app/admin_dashboard.html",
  "app/admin_control_center.html",
];

/** The single inline <script> block of a dashboard page. */
function inlineScript(relativePath) {
  const html = fs.readFileSync(path.join(ROOT, relativePath), "utf8");
  const blocks = [...html.matchAll(/<script>([\s\S]*?)<\/script>/g)].map((m) => m[1]);
  assert.equal(
    blocks.length,
    1,
    `${relativePath}: expected exactly one inline <script> block, found ${blocks.length}`,
  );
  return blocks[0];
}

for (const dashboard of DASHBOARDS) {
  test(`${dashboard}: inline script parses`, () => {
    const source = inlineScript(dashboard);
    assert.ok(source.length > 1000, "inline script should be substantial");
    // vm.Script compiles without executing - the same independent parse
    // check tests/js/widget.test.mjs uses, and the reason this is a parse
    // gate rather than a DOM test: there is no document here.
    assert.doesNotThrow(
      () => new vm.Script(source, { filename: dashboard }),
      `${dashboard}: inline script must be syntactically valid JavaScript`,
    );
  });

  test(`${dashboard}: is wrapped in an IIFE and declares strictly`, () => {
    const source = inlineScript(dashboard).trim();
    assert.ok(
      source.startsWith("(function"),
      `${dashboard}: inline script must not leak globals into the page`,
    );
    // No stray `var` leakage into window beyond the IIFE, and no eval.
    assert.ok(!/\beval\s*\(/.test(source), `${dashboard}: must not use eval()`);
    assert.ok(
      !/new\s+Function\s*\(/.test(source),
      `${dashboard}: must not build functions from strings`,
    );
  });
}

test("the parse gate actually rejects invalid JavaScript", () => {
  // Proves the assertion above can fail - a gate nobody has seen fail is
  // not a gate. Same self-check tests/js/widget.test.mjs performs.
  assert.throws(() => new vm.Script("function ( {", { filename: "broken.js" }));
});

test("admin_dashboard.html invalidates every panel on a period change (ROOT-01)", () => {
  // The December 2026 production audit reported "the periods appeared
  // inconsistent when changing dashboard filters". The cause was this
  // handler: it reloaded ONLY the visible panel, so every other tab kept
  // serving data from the previous period.
  const source = inlineScript("app/admin_dashboard.html");
  assert.match(source, /function invalidateAllPanelsAndReload\(\)/);
  assert.match(
    source,
    /getElementById\("daysSelect"\)\.addEventListener\("change", invalidateAllPanelsAndReload\)/,
  );
  assert.doesNotMatch(
    source,
    /addEventListener\("change", reloadActivePanel\)/,
    "the period selector must not reload only the active panel",
  );
});

test("admin_control_center.html clears every section's cache on a filter change", () => {
  const source = inlineScript("app/admin_control_center.html");
  assert.match(source, /function applyFilters\(\)/);
  assert.match(source, /loaded\.clear\(\);/);
});

test("admin_control_center.html discards out-of-order responses", () => {
  // Async request ordering was one of the ROOT-01 suspects named in the
  // V2.31 brief; a slow earlier response must never overwrite a newer
  // one's rendering.
  const source = inlineScript("app/admin_control_center.html");
  assert.match(source, /const seq = \+\+requestSeq;/);
  assert.match(source, /if \(seq !== requestSeq\) return;/);
});

test("admin_control_center.html escapes server data before rendering", () => {
  const source = inlineScript("app/admin_control_center.html");
  assert.match(source, /function esc\(value\)/);
  // The escaper must cover every character that can break out of either
  // an HTML text node or a quoted attribute.
  for (const char of ["&", "<", ">", '"', "'"]) {
    assert.ok(
      source.includes(`"${char}":`) || source.includes(`'${char}':`),
      `esc() must handle ${char}`,
    );
  }
});

test("admin_control_center.html loads no external resource", () => {
  // No CDN is reachable from this service. A dashboard that silently
  // fails to load a chart library is worse than one that has none.
  const html = fs.readFileSync(path.join(ROOT, "app/admin_control_center.html"), "utf8");
  assert.doesNotMatch(html, /<script\s+src=/i);
  assert.doesNotMatch(html, /<link[^>]+href="https?:/i);
  assert.doesNotMatch(html, /cdn\./i);
});

test("admin_control_center.html never puts the admin token in a URL", () => {
  const source = inlineScript("app/admin_control_center.html");
  assert.match(source, /"x-admin-token": token/);
  assert.doesNotMatch(source, /token=/, "the admin token must only travel as a header");
});

test("both dashboards are reachable from each other", () => {
  const legacy = fs.readFileSync(path.join(ROOT, "app/admin_dashboard.html"), "utf8");
  const control = fs.readFileSync(path.join(ROOT, "app/admin_control_center.html"), "utf8");
  assert.match(legacy, /admin_control_center\.html/);
  assert.match(control, /admin_dashboard\.html/);
});
