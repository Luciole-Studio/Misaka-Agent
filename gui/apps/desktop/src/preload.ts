import { contextBridge, ipcRenderer } from "electron";

// The startup screen gets no native APIs. The main process also authenticates
// the WebContents, top-level frame and current service origin on every call.
if (process.isMainFrame && location.protocol === "http:" && location.hostname === "127.0.0.1") {
  ipcRenderer.on("misaka:flush-before-update", () => {
    window.dispatchEvent(new Event("misaka:flush-before-update"));
  });
  contextBridge.exposeInMainWorld("misakaDesktop", {
    loadState: (): Promise<Record<string, string>> => ipcRenderer.invoke("misaka:load-state"),
    saveState: (key: string, value: string): Promise<void> => ipcRenderer.invoke("misaka:save-state", key, value),
    getPairCode: (): Promise<string> => ipcRenderer.invoke("misaka:pair"),
    maintenance: (action: "directory" | "backup" | "restore"): Promise<void> =>
      ipcRenderer.invoke("misaka:maintenance", action),
    chooseDirectory: (): Promise<string | null> => ipcRenderer.invoke("misaka:directory"),
    skin: (value?: string): Promise<string> => ipcRenderer.invoke("misaka:skin", value),
    openAuthorization: (url: string): Promise<void> => ipcRenderer.invoke("misaka:authorize", url),
    updates: (action: string, mode?: string) => ipcRenderer.invoke("misaka:updates", action, mode),
    openBrowser: (): Promise<void> => ipcRenderer.invoke("misaka:browser")
  });
}
