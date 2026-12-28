const { app, BrowserWindow, ipcMain, dialog, shell } = require("electron");
const { spawn, execFile } = require("node:child_process");
const fs = require("node:fs");
const path = require("node:path");

if (process.argv && process.argv.includes("--startup-test") && process.env.SCREENFILTER_STARTUP_TEST_PROFILE)
  app.setPath("userData", process.env.SCREENFILTER_STARTUP_TEST_PROFILE);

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
  return win.loadFile(path.join(__dirname, "index.html"));
}
function executablePath() {
  return app.isPackaged
    ? path.join(process.resourcesPath, "ItsGiving.exe")
    : path.resolve(__dirname, "resources", "ItsGiving.exe");
}
function obsInstallerPath() {
  return path.join(app.getPath("userData"), "OBS-Studio-33.0.3-Windows-x64-Installer.exe");
}
function obsRepairScript(root) {
  if (typeof root !== "string") return null;
  return [
    path.join(root, "core", "win-dshow", "data", "virtualcam-install.bat"),
    path.join(root, "data", "obs-plugins", "win-dshow", "virtualcam-install.bat")
  ].find(file => fs.existsSync(file));
}
async function findInstalledObs() {
  try {
    const saved = JSON.parse(fs.readFileSync(path.join(app.getPath("userData"), "obs-location.json"), "utf8"));
    if (typeof saved.root === "string" && fs.existsSync(path.join(saved.root, "bin", "64bit", "obs64.exe")))
      return saved.root;
  } catch (_) {}
  const roots = [
    ...[process.env.ProgramFiles, process.env["ProgramFiles(x86)"]]
      .filter(Boolean).map(dir => path.join(dir, "obs-studio")),
    ...[process.env.LOCALAPPDATA].filter(Boolean).map(dir => path.join(dir, "Programs", "obs-studio"))
  ];
  const locate = candidates => candidates.find(root =>
    fs.existsSync(path.join(root, "bin", "64bit", "obs64.exe")));
  const standard = locate(roots);
  if (standard) return standard;
  // OBS may have been installed in a custom directory.
  const command = "$ErrorActionPreference='SilentlyContinue'; " +
    "$keys=@('HKLM:\\Software\\Microsoft\\Windows\\CurrentVersion\\Uninstall\\*'," +
    "'HKLM:\\Software\\WOW6432Node\\Microsoft\\Windows\\CurrentVersion\\Uninstall\\*'," +
    "'HKCU:\\Software\\Microsoft\\Windows\\CurrentVersion\\Uninstall\\*'); " +
    "Get-ItemProperty $keys | Where-Object { $_.DisplayName -like 'OBS Studio*' } | " +
    "ForEach-Object { '__OBS_REGISTERED__'; if ($_.InstallLocation) { $_.InstallLocation } }";
  const custom = await new Promise(resolve => {
    execFile("powershell.exe", ["-NoProfile", "-NonInteractive", "-Command", command],
      { windowsHide: true, timeout: 10000 }, (error, stdout) => {
        if (error) return resolve(null);
        resolve(String(stdout || "").split(/\r?\n/).map(s => s.trim()).filter(Boolean));
      });
  });
  if (!custom) throw new Error("Could not check the installed OBS location.");
  return locate(custom) || (custom.includes("__OBS_REGISTERED__") ? true : null);
}
function downloadObsInstaller(installer) {
  return new Promise(resolve => {
    const command = "$ErrorActionPreference='Stop'; try { " +
      "$ProgressPreference='SilentlyContinue'; $file=$env:SCREENFILTER_OBS_INSTALLER; $hash='700be33c01468c2a1e43820bbcc49ba914f570f0f82250022bb680fba43b2a67'; " +
      "if (!(Test-Path -LiteralPath $file) -or (Get-FileHash -LiteralPath $file -Algorithm SHA256).Hash -ne $hash) { " +
      "$part=$file+'.part'; Invoke-WebRequest -UseBasicParsing -Uri 'https://github.com/obsproject/obs-studio/releases/download/33.0.3/OBS-Studio-33.0.3-Windows-x64-Installer.exe' -OutFile $part; " +
      "if ((Get-FileHash -LiteralPath $part -Algorithm SHA256).Hash -ne $hash) { Remove-Item -LiteralPath $part; exit 1 }; " +
      "Move-Item -LiteralPath $part -Destination $file -Force }; exit 0 } catch { exit 1 }";
    execFile("powershell.exe", ["-NoProfile", "-NonInteractive", "-Command", command], {
      windowsHide: true, env: { ...process.env, SCREENFILTER_OBS_INSTALLER: installer }
    }, error => resolve(!error));
  });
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
  installingObs = true;
  try {
    const installed = await findInstalledObs();
    const repair = obsRepairScript(installed);
    const installer = obsInstallerPath();
    if (installed && !repair) {
      return { ok: !automatic, message: "OBS Studio is already installed. Close OBS and other camera apps, then retry. If Virtual Camera is still unavailable, check the virtual camera component in your OBS installation." };
    }
    if (!automatic || !installed) {
      const answer = await dialog.showMessageBox(win, {
        type: "question", buttons: [repair ? "Repair virtual camera" : "Install OBS Studio", "Cancel"], defaultId: 0, cancelId: 1,
        title: "Set up OBS Studio",
        message: "Install or repair OBS Studio?",
        detail: "Windows will request administrator approval. If OBS is missing, ScreenFilter will download the official installer."
      });
      if (answer.response !== 0) return { ok: false, message: "OBS installation canceled." };
    }
    setPhase("installing", repair
      ? "Repairing OBS Virtual Camera. Approve the Windows administrator prompt."
      : "Downloading OBS Studio from the official release.");
    if (!installed) {
      if (!(await downloadObsInstaller(installer))) {
        const message = "Could not download or verify OBS Studio. Check your internet connection and retry.";
        setPhase("error", message);
        return { ok: false, message };
      }
      setPhase("installing", "Installing OBS Studio. Approve the Windows administrator prompt.");
    }
    const ok = await (repair ? runObsRepair(repair) : runObsInstaller(installer));
    const message = ok ? "OBS Studio setup completed." : "OBS setup failed or administrator approval was canceled.";
    setPhase(ok ? "stopped" : "error", message);
    return { ok, message };
  } catch (error) {
    return { ok: false, message: "OBS setup was skipped. " + error.message + " Check OBS Studio and retry." };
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
    const logFile = path.join(app.getPath("userData"), "camera-engine.log");
    callOutput = options.callOutput === true;
    const args = ["--status-file", statusFile, "--engine-log", logFile, callOutput ? "--require-vcam" : "--no-vcam"];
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
        code === 0 || stopping ? "Camera stopped." : "Camera engine exited before starting. Open the engine log for details.");
      if (code !== 0 && !stopping) addLog("Engine log: " + logFile);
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
  ipcMain.handle("app:engine-log", () => shell.openPath(path.join(app.getPath("userData"), "camera-engine.log")));
  ipcMain.handle("app:select-obs", async () => {
    if (worker || installingObs) return { ok: false, message: "Stop the camera before changing OBS." };
    const result = await dialog.showOpenDialog(win, {
      title: "Choose OBS Studio executable",
      properties: ["openFile"], filters: [{ name: "OBS Studio", extensions: ["exe"] }]
    });
    if (result.canceled || !result.filePaths.length) return { ok: false, message: "Selection canceled." };
    const exe = result.filePaths[0];
    const root = path.dirname(path.dirname(path.dirname(exe)));
    if (path.basename(exe).toLowerCase() !== "obs64.exe" ||
        !fs.existsSync(path.join(root, "bin", "64bit", "obs64.exe")))
      return { ok: false, message: "Choose obs64.exe inside the OBS bin/64bit folder." };
    try {
      fs.writeFileSync(path.join(app.getPath("userData"), "obs-location.json"), JSON.stringify({ root }));
      return { ok: true, message: "Existing OBS Studio selected. ScreenFilter will use this installation." };
    } catch (error) { return { ok: false, message: "Could not save OBS location: " + error.message }; }
  });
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
      detail: "Use Set up / repair OBS in Camera control. ScreenFilter offers a download only when OBS is missing. Close OBS after setup, then enable Video call output and start ScreenFilter. In your call app, choose OBS Virtual Camera in its camera settings. Apps must support virtual cameras."
    });
  });
  const loaded = createWindow();
  if (process.argv && process.argv.includes("--startup-test") && process.env.SCREENFILTER_STARTUP_TEST_PATH) {
    const finish = (ok, message) => {
      try { fs.writeFileSync(process.env.SCREENFILTER_STARTUP_TEST_PATH, JSON.stringify({ ok, message })); } catch (_) {}
      app.exit(ok ? 0 : 1);
    };
    win.webContents.on("render-process-gone", () => finish(false, "Renderer exited"));
    loaded.then(() => finish(true, "Desktop window loaded"), error => finish(false, error.message));
  }
});
app.on("before-quit", stopEngine);
app.on("window-all-closed", () => { if (process.platform !== "darwin") app.quit(); });
