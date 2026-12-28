const { app, BrowserWindow, ipcMain, dialog } = require("electron");
const { spawn } = require("node:child_process");
const fs = require("node:fs");
const path = require("node:path");

let win;
let worker = null;
let phase = "stopped";
let callOutput = false;
let workerLog = [];

function send(channel, payload) {
  if (win && !win.isDestroyed()) win.webContents.send(channel, payload);
}
function setPhase(next, message) {
  phase = next;
  send("app:state", { phase, callOutput, message });
}
function addLog(line) {
  const clean = String(line).replace(/[\u0000-\u0008\u000b\u000c\u000e-\u001f]/g, "").trim();
  if (!clean) return;
  workerLog.push(clean);
  workerLog = workerLog.slice(-120);
  send("app:log", clean);
}
function createWindow() {
  win = new BrowserWindow({
    width: 940, height: 740, minWidth: 640, minHeight: 520,
    backgroundColor: "#101014", title: "ScreenFilter",
    webPreferences: {
      preload: path.join(__dirname, "preload.cjs"),
      contextIsolation: true, nodeIntegration: false, sandbox: true
    }
  });
  win.on("close", stopEngine);
  win.loadFile(path.join(__dirname, "index.html"));
}
function executablePath() {
  return app.isPackaged
    ? path.join(process.resourcesPath, "ItsGiving.exe")
    : path.resolve(__dirname, "resources", "ItsGiving.exe");
}
function startEngine(options = {}) {
  if (worker) return { ok: false, message: "Camera is already running or starting." };
  const exe = executablePath();
  if (!fs.existsSync(exe)) return { ok: false, message: "Camera engine is missing. Rebuild the desktop package." };
  let directory;
  try {
    directory = fs.mkdtempSync(path.join(app.getPath("temp"), "screenfilter-"));
    const statusFile = path.join(directory, "status.json");
    callOutput = options.callOutput === true;
    const args = ["--status-file", statusFile, callOutput ? "--require-vcam" : "--no-vcam"];
    if (Number.isInteger(options.camera) && options.camera >= 0 && options.camera <= 9)
      args.push("--camera", String(options.camera));
    if (options.size === "640x480") args.push("--size", "640x480");
    const child = spawn(exe, args, { windowsHide: true, stdio: ["ignore", "pipe", "pipe"] });
    worker = child;
    setPhase("starting", "Opening your camera and loading tracking models.");
    let lastStatus = "";
    const poll = setInterval(() => {
      try {
        const raw = fs.readFileSync(statusFile, "utf8");
        if (raw === lastStatus) return;
        lastStatus = raw;
        const status = JSON.parse(raw);
        if (status.state === "live" && phase !== "stopping") setPhase("live", status.message);
        if (status.state === "error") {
          addLog(status.message);
          setPhase("error", status.message);
        }
      } catch (_) { /* The engine may not have written its status yet. */ }
    }, 250);
    child.stdout.on("data", chunk => chunk.toString().split(/\r?\n/).forEach(addLog));
    child.stderr.on("data", chunk => chunk.toString().split(/\r?\n/).forEach(addLog));
    child.on("error", err => addLog("Launch error: " + err.message));
    child.on("close", code => {
      clearInterval(poll);
      // Read a final error even if the engine exited between polling ticks.
      try {
        const status = JSON.parse(fs.readFileSync(statusFile, "utf8"));
        if (status.state === "error") setPhase("error", status.message);
      } catch (_) {}
      const failed = phase === "error";
      const stopping = phase === "stopping";
      worker = null;
      if (!failed) setPhase(code === 0 || stopping ? "stopped" : "error",
        code === 0 || stopping ? "Camera stopped." : "Camera engine exited. Check camera permissions and setup.");
      addLog("Camera engine exited (" + code + ").");
      try { fs.rmSync(directory, { recursive: true, force: true }); } catch (_) {}
    });
    return { ok: true, message: "Starting camera." };
  } catch (error) {
    if (directory) { try { fs.rmSync(directory, { recursive: true, force: true }); } catch (_) {} }
    return { ok: false, message: error.message };
  }
}
function stopEngine() {
  if (!worker) return { ok: true, message: "Camera is stopped." };
  setPhase("stopping", "Stopping camera.");
  worker.kill();
  return { ok: true, message: "Stop requested." };
}
app.whenReady().then(() => {
  ipcMain.handle("engine:start", (_event, options) => startEngine(options));
  ipcMain.handle("engine:stop", () => stopEngine());
  ipcMain.handle("engine:status", () => ({ phase, callOutput, logs: workerLog }));
  ipcMain.handle("app:obs-help", async () => {
    await dialog.showMessageBox(win, {
      type: "info", title: "Video call setup",
      message: "Set up OBS Virtual Camera",
      detail: "Install OBS Studio to register OBS Virtual Camera. Close OBS, then enable Video call output and start ScreenFilter. In your call app, choose OBS Virtual Camera in its camera settings. Apps must support virtual cameras. ScreenFilter cannot change another app's camera selection."
    });
  });
  createWindow();
});
app.on("before-quit", stopEngine);
app.on("window-all-closed", () => { if (process.platform !== "darwin") app.quit(); });
