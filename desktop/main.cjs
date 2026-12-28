const { app, BrowserWindow, ipcMain, dialog } = require("electron");
const { spawn, execFile } = require("node:child_process");
const fs = require("node:fs");
const path = require("node:path");

let win;
let worker = null;
let phase = "stopped";
let callOutput = false;
let installingObs = false;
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
function obsInstallerPath() {
  const directory = app.isPackaged
    ? path.join(process.resourcesPath, "obs")
    : path.join(__dirname, "resources", "obs");
  return path.join(directory, "OBS-Studio-33.0.3-Windows-x64-Installer.exe");
}
function obsRepairScript() {
  const root = path.join(process.env.ProgramFiles || "C:\\Program Files", "obs-studio");
  return [
    path.join(root, "core", "win-dshow", "data", "virtualcam-install.bat"),
    path.join(root, "data", "obs-plugins", "win-dshow", "virtualcam-install.bat")
  ].find(file => fs.existsSync(file));
}
function runObsInstaller(installer) {
  return new Promise(resolve => {
    // Windows handles the administrator consent prompt through RunAs.
    const command = "$ErrorActionPreference='Stop'; try { " +
      "$p=Start-Process -FilePath $env:SCREENFILTER_OBS_INSTALLER -ArgumentList '/S' -Verb RunAs -Wait -PassThru; " +
      "exit $p.ExitCode } catch { exit 1 }";
    execFile("powershell.exe", ["-NoProfile", "-NonInteractive", "-Command", command], {
      windowsHide: true, env: { ...process.env, SCREENFILTER_OBS_INSTALLER: installer }
    }, error => resolve(!error));
  });
}
function runObsRepair(script) {
  return new Promise(resolve => {
    // Run OBS's own virtual-camera setup script with Windows administrator consent.
    const command = "$ErrorActionPreference='Stop'; try { " +
      "$commandLine='/d /c \"\"' + $env:SCREENFILTER_OBS_REPAIR + '\" < NUL\"'; " +
      "$p=Start-Process -FilePath $env:ComSpec -ArgumentList $commandLine -Verb RunAs -Wait -PassThru; " +
      "exit $p.ExitCode } catch { exit 1 }";
    execFile("powershell.exe", ["-NoProfile", "-NonInteractive", "-Command", command], {
      windowsHide: true, env: { ...process.env, SCREENFILTER_OBS_REPAIR: script }
    }, error => resolve(!error));
  });
}
async function installObs(automatic = false) {
  if (worker || installingObs) return { ok: false, message: "Stop the camera and wait for setup to finish." };
  const repair = obsRepairScript();
  const installer = obsInstallerPath();
  if (!repair && !fs.existsSync(installer)) return { ok: false, message: "Bundled OBS installer is missing. Rebuild the desktop app." };
  installingObs = true;
  try {
    if (!automatic) {
      const answer = await dialog.showMessageBox(win, {
        type: "question", buttons: ["Install OBS Studio", "Cancel"], defaultId: 0, cancelId: 1,
        title: "Set up OBS Studio",
        message: "Install or repair OBS Studio?",
        detail: "Windows will request administrator approval. ScreenFilter will repair the installed virtual camera or install the bundled OBS Studio."
      });
      if (answer.response !== 0) return { ok: false, message: "OBS installation canceled." };
    }
    setPhase("installing", repair
      ? "Repairing OBS Virtual Camera. Approve the Windows administrator prompt."
      : "Installing OBS Studio. Approve the Windows administrator prompt.");
    const ok = await (repair ? runObsRepair(repair) : runObsInstaller(installer));
    const message = ok ? "OBS Studio setup completed." : "OBS setup failed or administrator approval was canceled.";
    setPhase(ok ? "stopped" : "error", message);
    return { ok, message };
  } finally { installingObs = false; }
}
function startEngine(options = {}, retried = false) {
  if (worker || installingObs) return { ok: false, message: "Camera or setup is already running." };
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
    let needsObs = false;
    function handleStatus(status) {
      if (status.state === "live" && phase !== "stopping") setPhase("live", status.message);
      if (status.state === "error") {
        needsObs = status.message.startsWith("OBS Virtual Camera is unavailable");
        addLog(status.message);
        setPhase("error", needsObs && retried
          ? "OBS Virtual Camera is still unavailable after setup. Close OBS and other camera tools, then retry or repair OBS Studio."
          : status.message);
      }
    }
    const poll = setInterval(() => {
      try {
        const raw = fs.readFileSync(statusFile, "utf8");
        if (raw === lastStatus) return;
        lastStatus = raw;
        const status = JSON.parse(raw);
        handleStatus(status);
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
        if (status.state === "error") handleStatus(status);
      } catch (_) {}
      const failed = phase === "error";
      const stopping = phase === "stopping";
      worker = null;
      if (!failed) setPhase(code === 0 || stopping ? "stopped" : "error",
        code === 0 || stopping ? "Camera stopped." : "Camera engine exited. Check camera permissions and setup.");
      addLog("Camera engine exited (" + code + ").");
      try { fs.rmSync(directory, { recursive: true, force: true }); } catch (_) {}
      if (needsObs && callOutput && !retried && !stopping) {
        installObs(true).then(result => {
          if (result.ok) startEngine(options, true);
          else setPhase("error", result.message);
        }).catch(error => setPhase("error", "OBS setup failed: " + error.message));
      }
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
  ipcMain.handle("app:install-obs", () => installObs());
  ipcMain.handle("app:credits", async () => {
    const file = app.isPackaged
      ? path.join(process.resourcesPath, "REACTION-CREDITS.md")
      : path.resolve(__dirname, "..", "assets", "REACTION-CREDITS.md");
    let detail = "Reaction credits are available in the project repository.";
    try { detail = fs.readFileSync(file, "utf8"); } catch (_) {}
    await dialog.showMessageBox(win, { type: "info", title: "Reaction credits",
      message: "Reaction photo credits and licenses", detail });
  });
  ipcMain.handle("app:obs-help", async () => {
    await dialog.showMessageBox(win, {
      type: "info", title: "Video call setup",
      message: "Set up OBS Virtual Camera",
      detail: "Use Install OBS Studio in Camera control for the bundled installer. Close OBS after setup, then enable Video call output and start ScreenFilter. In your call app, choose OBS Virtual Camera in its camera settings. Apps must support virtual cameras."
    });
  });
  createWindow();
});
app.on("before-quit", stopEngine);
app.on("window-all-closed", () => { if (process.platform !== "darwin") app.quit(); });
