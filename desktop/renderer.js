const $ = id => document.getElementById(id);
let setupPending = false;
let cameraBusy = false;
const log = line => {
  const box = $("logs");
  box.textContent = (box.textContent + "\n" + line).slice(-18000);
  box.scrollTop = box.scrollHeight;
};
function state(value) {
  const busy = ["starting", "live", "stopping"].includes(value.phase);
  cameraBusy = busy;
  const labels = { stopped: "Stopped", starting: "Starting", live: "Running", stopping: "Stopping", error: "Needs attention" };
  $("status").textContent = labels[value.phase] || "Stopped";
  $("status").classList.toggle("running", value.phase === "live");
  $("start").disabled = busy || setupPending;
  $("stop").disabled = !busy || value.phase === "stopping";
  $("call-output").disabled = busy;
  $("install-obs").disabled = busy || setupPending;
  $("camera").disabled = busy;
  $("size").disabled = busy;
  const status = $("output-status");
  status.classList.toggle("error", value.phase === "error");
  status.textContent = value.message || outputHint();
}
function outputHint() {
  return $("call-output").checked
    ? "Video call output is enabled for the next start. OBS Studio must be installed."
    : "Local preview only. Enable video call output to share reactions in calls.";
}
$("call-output").addEventListener("change", () => {
  $("output-status").classList.remove("error");
  $("output-status").textContent = outputHint();
});
$("start").addEventListener("click", async () => {
  try {
    const result = await window.itsGiving.start({
      camera: Number($("camera").value), size: $("size").value,
      callOutput: $("call-output").checked
    });
    if (!result.ok) state({ phase: "error", message: result.message });
    log(result.message);
  } catch (error) { state({ phase: "error", message: error.message }); }
});
$("stop").addEventListener("click", async () => {
  const result = await window.itsGiving.stop();
  log(result.message);
});
$("obs").addEventListener("click", () => window.itsGiving.obsHelp());
$("install-obs").addEventListener("click", async () => {
  if (setupPending) return;
  setupPending = true;
  $("install-obs").disabled = true;
  $("start").disabled = true;
  try {
    const result = await window.itsGiving.installObs();
    $("output-status").textContent = result.message;
    $("output-status").classList.toggle("error", !result.ok);
    log(result.message);
  } catch (error) { log("OBS setup: " + error.message); }
  finally {
    setupPending = false;
    $("install-obs").disabled = cameraBusy;
    $("start").disabled = cameraBusy;
  }
});
window.itsGiving.onObsProgress(percent => {
  if (percent !== null) $("output-status").textContent = "Downloading OBS Studio… " + percent + "%";
});
window.itsGiving.onState(state);
window.itsGiving.onLog(log);
window.itsGiving.status().then(value => {
  if (value.phase === "stopped") state({ phase: "stopped", message: outputHint() });
  else state(value);
  value.logs.forEach(log);
});
