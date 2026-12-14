"use strict";

/**
 * Puente seguro entre el renderer y el proceso principal.
 * Solo expone acciones concretas: nada de Node en la web.
 */

const { contextBridge, ipcRenderer } = require("electron");

contextBridge.exposeInMainWorld("edgetape", {
  isDesktop: true,
  openExternal: (url) => ipcRenderer.invoke("edgetape:open-external", url),
  revealStorage: () => ipcRenderer.invoke("edgetape:reveal-storage"),
  info: () => ipcRenderer.invoke("edgetape:info"),
});
