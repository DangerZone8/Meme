import test from "node:test";
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { EventEmitter } from "node:events";
import path from "node:path";
import vm from "node:vm";

const source = readFileSync(new URL("../desktop/main.cjs", import.meta.url), "utf8");
async function fixture({ exists = true, installed = false, response = 0, installError = null } = {}) {
  const handlers = new Map(), installs = [], children = [], states = [];
  const electron = {
    app: { isPackaged: true, whenReady: () => Promise.resolve(), getPath: () => "/temp", on() {}, quit() {} },
    BrowserWindow: class {
      constructor() { this.webContents = { send: (channel, value) => states.push([channel, value]) }; }
      isDestroyed() { return false; }
      on() {} loadFile() {}
    },
    ipcMain: { handle(name, fn) { handlers.set(name, fn); } },
    dialog: { showMessageBox: async () => ({ response }) }
  };
  const fs = {
    existsSync: file => file.endsWith("virtualcam-install.bat") ? installed : exists,
    mkdtempSync: () => "/temp/session",
    readFileSync: () => JSON.stringify({ state: "error", message: "OBS Virtual Camera is unavailable. Install OBS Studio." }),
    rmSync() {}
  };
  const childProcess = {
    spawn() {
      const child = new EventEmitter();
      child.stdout = new EventEmitter(); child.stderr = new EventEmitter(); child.kill = () => {};
      children.push(child);
      return child;
    },
    execFile(command, args, options, callback) {
      installs.push({ command, args, options });
      callback(installError);
    }
  };
  vm.runInNewContext(source, {
    require(name) {
      if (name === "electron") return electron;
      if (name === "node:fs") return fs;
      if (name === "node:path") return path;
      if (name === "node:child_process") return childProcess;
      throw new Error(name);
    },
    process: { resourcesPath: "/app/resources", platform: "win32", env: { ProgramFiles: "/programs" } },
    __dirname: "/app", setInterval: () => 1, clearInterval() {}
  });
  await Promise.resolve();
  return { handlers, installs, children, states };
}
test("manual setup requires confirmation and reports canceled elevation", async () => {
  const canceled = await fixture({ response: 1 });
  assert.equal((await canceled.handlers.get("app:install-obs")()).ok, false);
  assert.equal(canceled.installs.length, 0);
  const failed = await fixture({ installError: new Error("Canceled") });
  assert.equal((await failed.handlers.get("app:install-obs")()).ok, false);
  const missing = await fixture({ exists: false });
  assert.match((await missing.handlers.get("app:install-obs")()).message, /missing/);
});
test("call output installs missing OBS and retries the camera once", async () => {
  const app = await fixture();
  assert.equal(app.handlers.get("engine:start")(null, { callOutput: true }).ok, true);
  app.children[0].emit("close", 1);
  await new Promise(resolve => setImmediate(resolve));
  assert.equal(app.installs.length, 1);
  assert.equal(app.installs[0].command, "powershell.exe");
  assert.match(app.installs[0].args.at(-1), /RunAs/);
  assert.match(app.installs[0].args.at(-1), /\/S/);
  assert.equal(app.children.length, 2);
  app.children[1].emit("close", 1);
  await new Promise(resolve => setImmediate(resolve));
  assert.equal(app.installs.length, 1);
});
test("an existing OBS installation repairs its virtual camera before retrying", async () => {
  const app = await fixture({ installed: true });
  app.handlers.get("engine:start")(null, { callOutput: true });
  app.children[0].emit("close", 1);
  await new Promise(resolve => setImmediate(resolve));
  assert.equal(app.installs.length, 1);
  assert.match(app.installs[0].options.env.SCREENFILTER_OBS_REPAIR, /virtualcam-install\.bat$/);
  assert.equal(app.children.length, 2);
});
