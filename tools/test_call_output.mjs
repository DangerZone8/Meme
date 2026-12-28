import test from "node:test";
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import vm from "node:vm";

const source = readFileSync(new URL("../desktop/renderer.js", import.meta.url), "utf8");
function fixture() {
  const elements = new Map();
  function element(id) {
    if (!elements.has(id)) {
      const handlers = {};
      const classes = new Set();
      elements.set(id, {
        value: id === "camera" ? "1" : "640x480",
        checked: id === "call-output", textContent: "", disabled: false,
        classList: {
          toggle(name, on) { if (on) classes.add(name); else classes.delete(name); },
          remove(name) { classes.delete(name); },
          contains(name) { return classes.has(name); }
        },
        addEventListener(name, fn) { handlers[name] = fn; },
        fire(name) { return handlers[name](); }
      });
    }
    return elements.get(id);
  }
  let onState;
  const requests = [];
  const api = {
    start: async options => { requests.push(options); return { ok: true, message: "Starting" }; },
    stop: async () => ({ ok: true, message: "Stopping" }),
    status: async () => ({ phase: "stopped", logs: [] }),
    obsHelp: async () => {},
    installObs: async () => ({ ok: true, message: "OBS installer opened." }),
    onState: fn => { onState = fn; },
    onObsProgress: () => {},
    onLog: () => {}
  };
  vm.runInNewContext(source, { document: { getElementById: element }, window: { itsGiving: api } });
  return { element, requests, emit: value => onState(value) };
}

test("call output is passed to the engine and locked while running", async () => {
  const app = fixture();
  await Promise.resolve();
  await app.element("start").fire("click");
  assert.equal(app.requests[0].callOutput, true);
  assert.equal(app.requests[0].camera, 1);
  app.emit({ phase: "live", message: "OBS Virtual Camera is publishing." });
  assert.equal(app.element("call-output").disabled, true);
  assert.equal(app.element("stop").disabled, false);
  assert.match(app.element("output-status").textContent, /publishing/);
  app.emit({ phase: "stopped", message: "Camera stopped." });
  assert.equal(app.element("call-output").disabled, false);
});

test("preview mode and startup failures are visible", async () => {
  const app = fixture();
  await Promise.resolve();
  app.element("call-output").checked = false;
  app.element("call-output").fire("change");
  assert.match(app.element("output-status").textContent, /preview only/);
  await app.element("start").fire("click");
  assert.equal(app.requests[0].callOutput, false);
  app.emit({ phase: "error", message: "OBS Virtual Camera is unavailable." });
  assert.equal(app.element("output-status").classList.contains("error"), true);
  assert.equal(app.element("start").disabled, false);
});

test("on-demand OBS setup reports its result", async () => {
  const app = fixture();
  await Promise.resolve();
  await app.element("install-obs").fire("click");
  assert.match(app.element("output-status").textContent, /installer opened/);
  app.emit({ phase: "live", message: "Publishing" });
  assert.equal(app.element("install-obs").disabled, true);
});
