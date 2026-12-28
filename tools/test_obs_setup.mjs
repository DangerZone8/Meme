import test from "node:test";
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import path from "node:path";
import vm from "node:vm";

const source = readFileSync(new URL("../desktop/main.cjs", import.meta.url), "utf8");
async function fixture({ exists = true, response = 0, openError = "" } = {}) {
  const handlers = new Map();
  const opened = [];
  const electron = {
    app: { isPackaged: true, whenReady: () => Promise.resolve(), on() {}, quit() {} },
    BrowserWindow: class { on() {} loadFile() {} },
    ipcMain: { handle(name, fn) { handlers.set(name, fn); } },
    dialog: { showMessageBox: async () => ({ response }) },
    shell: { openPath: async file => { opened.push(file); return openError; } }
  };
  vm.runInNewContext(source, {
    require(name) {
      if (name === "electron") return electron;
      if (name === "node:fs") return { existsSync: () => exists };
      if (name === "node:path") return path;
      if (name === "node:child_process") return {};
      throw new Error(name);
    },
    process: { resourcesPath: "/app/resources", platform: "win32" },
    __dirname: "/app"
  });
  await Promise.resolve();
  return { install: () => handlers.get("app:install-obs")(), opened };
}

test("opens the bundled installer only after confirmation", async () => {
  const app = await fixture();
  assert.equal((await app.install()).ok, true);
  assert.match(app.opened[0], /obs.*OBS-Studio-33\.0\.3-Windows-x64-Installer\.exe/);
  const canceled = await fixture({ response: 1 });
  assert.equal((await canceled.install()).ok, false);
  assert.equal(canceled.opened.length, 0);
});
test("reports missing installer and launch failures", async () => {
  const missing = await fixture({ exists: false });
  assert.match((await missing.install()).message, /missing/);
  assert.equal(missing.opened.length, 0);
  const failed = await fixture({ openError: "Unable to open" });
  assert.match((await failed.install()).message, /Unable to open/);
});
