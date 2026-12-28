import test from "node:test";
import assert from "node:assert/strict";
import { readFileSync, mkdtempSync, existsSync, readFileSync as readFile, rmSync } from "node:fs";
import { tmpdir } from "node:os";
import path from "node:path";
import { createHash } from "node:crypto";
import vm from "node:vm";
import setup from "../desktop/obs-setup.cjs";

const source = readFileSync(new URL("../desktop/main.cjs", import.meta.url), "utf8");
async function fixture({ response = 0, downloadError = "", openError = "" } = {}) {
  const handlers = new Map(), opened = [], downloads = [];
  const electron = {
    app: { isPackaged: true, whenReady: () => Promise.resolve(), getPath: () => "/data", on() {}, quit() {} },
    BrowserWindow: class {
      constructor() { this.webContents = { send() {} }; }
      isDestroyed() { return false; }
      on() {} loadFile() {}
    },
    ipcMain: { handle(name, fn) { handlers.set(name, fn); } },
    dialog: { showMessageBox: async () => ({ response }) },
    shell: { openPath: async file => { opened.push(file); return openError; } },
    net: { fetch() {} }
  };
  vm.runInNewContext(source, {
    require(name) {
      if (name === "electron") return electron;
      if (name === "node:fs") return {};
      if (name === "node:path") return path;
      if (name === "node:child_process") return {};
      if (name === "./obs-setup.cjs") return { downloadInstaller: async dir => {
        downloads.push(dir);
        if (downloadError) throw new Error(downloadError);
        return "/cache/installer.exe";
      } };
      throw new Error(name);
    },
    process: { resourcesPath: "/app/resources", platform: "win32" }, __dirname: "/app"
  });
  await Promise.resolve();
  return { install: () => handlers.get("app:install-obs")(), opened, downloads };
}
test("downloads only after confirmation and reports setup errors", async () => {
  const app = await fixture();
  assert.equal((await app.install()).ok, true);
  assert.equal(app.downloads.length, 1);
  assert.equal(app.opened.length, 1);
  const canceled = await fixture({ response: 1 });
  assert.equal((await canceled.install()).ok, false);
  assert.equal(canceled.downloads.length, 0);
  const failed = await fixture({ downloadError: "Offline" });
  assert.match((await failed.install()).message, /Offline/);
  assert.equal(failed.opened.length, 0);
  const launch = await fixture({ openError: "Unable to open" });
  assert.match((await launch.install()).message, /Unable to open/);
});
test("download verifies content, caches it, and removes incomplete files", async () => {
  const directory = mkdtempSync(path.join(tmpdir(), "screenfilter-test-"));
  const bytes = Buffer.from("test installer");
  const spec = { name: "test.exe", url: "https://example.invalid/test", size: bytes.length,
    sha256: createHash("sha256").update(bytes).digest("hex") };
  try {
    let calls = 0;
    const fetchFile = async () => { calls++; return new Response(bytes); };
    const file = await setup.downloadInstaller(directory, fetchFile, () => {}, spec);
    assert.deepEqual(readFile(file), bytes);
    assert.equal(await setup.downloadInstaller(directory, fetchFile, () => {}, spec), file);
    assert.equal(calls, 1);
    const bad = { ...spec, name: "bad.exe", sha256: "0".repeat(64) };
    await assert.rejects(setup.downloadInstaller(directory, fetchFile, () => {}, bad), /checksum/);
    assert.equal(existsSync(path.join(directory, "bad.exe.part")), false);
    assert.equal(existsSync(path.join(directory, "bad.exe")), false);
    await assert.rejects(setup.downloadInstaller(directory, async () => new Response(null, { status: 503 }), () => {}, bad), /503/);
  } finally { rmSync(directory, { recursive: true, force: true }); }
});
