const $ = id => document.getElementById(id);
const log = line => {
  const box = $("logs");
  box.textContent = (box.textContent + "\n" + line).slice(-18000);
  box.scrollTop = box.scrollHeight;
};
function state(value) {
  const busy = ["starting", "live", "stopping", "installing"].includes(value.phase);
  const labels = { stopped: "Stopped", starting: "Starting", live: "Running", stopping: "Stopping", installing: "Installing OBS", error: "Needs attention" };
  $("status").textContent = labels[value.phase] || "Stopped";
  $("status").classList.toggle("running", value.phase === "live");
  $("start").disabled = busy;
  $("stop").disabled = !busy || value.phase === "stopping" || value.phase === "installing";
  $("call-output").disabled = busy;
  $("install-obs").disabled = busy;
  $("select-obs").disabled = busy;
  $("camera").disabled = busy;
  $("size").disabled = busy;
  const status = $("output-status");
  status.classList.toggle("error", value.phase === "error");
  status.textContent = value.message || outputHint();
}
function outputHint() {
  return $("call-output").checked
    ? "Video call output is enabled. ScreenFilter uses your existing OBS installation or offers to download it if missing."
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
$("credits").addEventListener("click", () => window.itsGiving.credits());
$("select-obs").addEventListener("click", async () => {
  try {
    const result = await window.itsGiving.selectObs();
    $("output-status").textContent = result.message;
    $("output-status").classList.toggle("error", !result.ok);
    log(result.message);
  } catch (error) { log("OBS selection: " + error.message); }
});
$("engine-log").addEventListener("click", async () => {
  try {
    const error = await window.itsGiving.engineLog();
    if (error) log("Engine log: " + error);
  } catch (error) { log("Engine log: " + error.message); }
});
$("install-obs").addEventListener("click", async () => {
  try {
    const result = await window.itsGiving.installObs();
    $("output-status").textContent = result.message;
    $("output-status").classList.toggle("error", !result.ok);
    log(result.message);
  } catch (error) { log("OBS setup: " + error.message); }
});
window.itsGiving.onState(state);
window.itsGiving.onLog(log);
window.itsGiving.status().then(value => {
  if (value.phase === "stopped") state({ phase: "stopped", message: outputHint() });
  else state(value);
  value.logs.forEach(log);
});
