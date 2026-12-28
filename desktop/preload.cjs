const { contextBridge, ipcRenderer } = require("electron");
contextBridge.exposeInMainWorld("itsGiving", {
  start: options => ipcRenderer.invoke("engine:start", options),
  stop: () => ipcRenderer.invoke("engine:stop"),
  status: () => ipcRenderer.invoke("engine:status"),
  obsHelp: () => ipcRenderer.invoke("app:obs-help"),
  installObs: () => ipcRenderer.invoke("app:install-obs"),
  engineLog: () => ipcRenderer.invoke("app:engine-log"),
  selectObs: () => ipcRenderer.invoke("app:select-obs"),
  credits: () => ipcRenderer.invoke("app:credits"),
  onState: callback => ipcRenderer.on("app:state", (_event, value) => callback(value)),
  onLog: callback => ipcRenderer.on("app:log", (_event, value) => callback(value))
});
