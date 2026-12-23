import { BrowserWindow, dialog, ipcMain, nativeImage, shell, type IpcMainInvokeEvent } from "electron";
import { basename, join } from "node:path";
import { authorizationUrl, skin } from "./appearance.js";
import { allowedDownloadName } from "./download.js";
import type { DesktopState } from "./state.js";
import type { ManagedService } from "./service-process.js";

export const icon = () => nativeImage.createFromPath(join(__dirname, "../build/brand-icon.png"));

const statusPage = (message: string, language: string, progress: string) => "data:text/html;charset=utf-8," + encodeURIComponent(`<!doctype html>
<html lang="${language}"><head><meta charset="utf-8"><title>Misaka</title>
<meta http-equiv="Content-Security-Policy" content="default-src 'none';style-src 'unsafe-inline';base-uri 'none'">
<style>
body{color-scheme:light dark;display:grid;place-content:center;min-height:100vh;margin:0;background:#191a1e;color:#f1f1f4;font:16px/1.7 'Segoe UI Variable Text',system-ui,'Microsoft YaHei UI',sans-serif}
main{text-align:center;max-width:32em;padding:2em}h1{font-weight:550;font-size:30px;letter-spacing:-1px;margin:0}
p{color:#c3c4cd}progress{accent-color:#c93560;width:160px;height:6px}
main{border:1px solid #81849042;border-radius:22px;min-width:16em;box-shadow:0 18px 46px #08091526}
main:before{content:"";display:block;width:32px;height:6px;background:#cb3860;margin:auto;border-radius:8px}
@media(prefers-color-scheme:light){body{background:#f6f7fa;color:#202126}p{color:#55586a}main{background:white}}
</style></head><body><main><h1>Misaka</h1><p>${message}</p><progress aria-label="${progress}"></progress></main></body></html>`);

function trustedDocument(url: string, origin?: string) {
  if (!origin) return false;
  try {
    const target = new URL(url);
    return target.origin === origin && target.pathname === "/" && !target.username && !target.password;
  } catch { return false; }
}

export function createWindow(
  external: boolean,
  current: () => ManagedService | undefined,
  state: () => DesktopState | undefined,
  maintenance: (action: "directory" | "backup" | "restore") => Promise<void>,
  integration: {
    updates(action: string, value?: string): Promise<unknown>;
    locale(value?: string): void;
    profile(): string;
    t(zh:string,en:string,ja:string):string;
  }
) {
  const t = integration.t;
  let origin: string | undefined;
  let splash: string | undefined;
  const overlay = process.platform === "win32" && !external;
  const controls = (theme?: string) => ({
    color: "#00000000", height: 42, symbolColor: theme?.endsWith("light") ? "#202126" : "#eeeff1"
  });
  const win = new BrowserWindow({
    autoHideMenuBar: true,
    ...(overlay ? { titleBarStyle: "hidden" as const, titleBarOverlay: controls() } : {}),
    title: "Misaka", icon: icon(), width: 1320, height: 840, minWidth: 420, minHeight: 500,
    backgroundColor: "#191a1e",
    webPreferences: {
      partition: "misaka-session", sandbox: true, contextIsolation: true, nodeIntegration: false,
      webSecurity: true, webviewTag: false, allowRunningInsecureContent: false,
      navigateOnDragDrop: false, spellcheck: false,
      preload: external ? undefined : join(__dirname, "preload.js")
    }
  });
  const contents = win.webContents;
  const session = contents.session;
  session.setPermissionCheckHandler((_wc, permission) => permission === "clipboard-sanitized-write");
  session.setPermissionRequestHandler((_wc, permission, callback) => callback(permission === "clipboard-sanitized-write"));
  session.webRequest.onBeforeRequest(({ url, resourceType }, callback) => {
    let allowed = false;
    if (resourceType === "mainFrame") {
      allowed = url === splash || trustedDocument(url, origin);
    } else if (origin && resourceType !== "subFrame") {
      allowed = url.startsWith(origin + "/") || url.startsWith("blob:" + origin + "/")
        || (resourceType === "image" && url.startsWith("data:image/"));
    }
    callback({ cancel: !allowed });
  });
  session.on("will-download", (event, item, source) => {
    const name = basename(item.getFilename());
    const allowed = origin && source === contents && trustedDocument(contents.getURL(), origin)
      && (item.getURL().startsWith("blob:" + origin + "/") || item.getURL().startsWith(origin + "/api/"));
    if (!allowed || !allowedDownloadName(name)) {
      event.preventDefault();
      return;
    }
    item.setSaveDialogOptions({ title: t("保存研究成果","Save research","研究成果を保存"), defaultPath: name, properties: ["showOverwriteConfirmation"] });
  });

  async function externalLink(url: string) {
    if (!trustedDocument(contents.getURL(), origin)) return;
    if (/^zotero:\/\/select\/library\/items\/[A-Z0-9]{8}$/.test(url)) {
      const answer = await dialog.showMessageBox(win, {
        type: "question", message: t("在本机 Zotero 中定位文献？","Open this item in Zotero?","Zotero で該当文献を表示しますか？"), detail: url,
        buttons: [t("取消","Cancel","キャンセル"), t("打开 Zotero","Open Zotero","Zotero を開く")], defaultId: 0, cancelId: 0
      });
      if (answer.response === 1 && trustedDocument(contents.getURL(), origin)) await shell.openExternal(url);
      return;
    }
    let target: URL;
    try { target = new URL(url); } catch { return; }
    if (!["https:", "http:"].includes(target.protocol) || target.username || target.password
        || target.origin === origin || target.href.length > 2048) return;
    const result = await dialog.showMessageBox(win, {
      type: "question", message: t("在系统浏览器中访问外部链接？","Open this link in your browser?","ブラウザでリンクを開きますか？"), detail: target.href,
      buttons: [t("取消","Cancel","キャンセル"), t("打开链接","Open link","リンクを開く")], defaultId: 0, cancelId: 0
    });
    if (result.response === 1) await shell.openExternal(target.href);
  }
  contents.setWindowOpenHandler(({ url }) => {
    void externalLink(url).catch(() => {});
    return { action: "deny" };
  });
  contents.on("will-frame-navigate", event => {
    if (event.isMainFrame && trustedDocument(event.url, origin)) return;
    event.preventDefault();
    if (event.isMainFrame) void externalLink(event.url).catch(() => {});
  });
  contents.on("will-redirect", event => event.preventDefault());
  contents.on("will-attach-webview", event => event.preventDefault());

  if (!external) {
    function authorize(event: IpcMainInvokeEvent) {
      const service = current();
      if (!service || origin !== service.origin || event.sender !== contents
          || event.senderFrame !== contents.mainFrame || !trustedDocument(event.senderFrame.url, origin)) {
        throw new Error(t("此操作仅限当前 Misaka 窗口。","Only available in the active Misaka window.","現在の Misaka ウィンドウでのみ利用可能です。"));
      }
      return service;
    }
    function authorizedState(event: IpcMainInvokeEvent) {
      authorize(event);
      const cache = state();
      if (!cache) throw new Error(t("本机草稿暂不可用。","Local drafts are unavailable.","ローカル下書きが利用できません。"));
      return cache;
    }
    ipcMain.handle("misaka:load-state", event => {
      const entries = authorizedState(event).load();
      integration.locale(entries["misaka:locale"]);
      if (overlay) win.setTitleBarOverlay(controls(entries["misaka:theme"]));
      return entries;
    });
    ipcMain.handle("misaka:save-state", (event, key, value) => {
      authorizedState(event).save(key, value);
      if (key === "misaka:locale") integration.locale(value);
      if (overlay && key === "misaka:theme") win.setTitleBarOverlay(controls(value));
    });
    ipcMain.handle("misaka:skin", (event, value) => {
      authorize(event);
      return skin(integration.profile(), value);
    });
    ipcMain.handle("misaka:authorize", (event, url) => {
      authorize(event);
      return shell.openExternal(authorizationUrl(url));
    });
    ipcMain.handle("misaka:updates", (event, action, value) => {
      authorize(event);
      if (typeof action !== "string" || (value !== undefined && typeof value !== "string"))
        throw new Error("update");
      return integration.updates(action, value);
    });
    ipcMain.handle("misaka:pair", event => authorize(event).getPairCode());
    ipcMain.handle("misaka:maintenance", async (event, action) => {
      authorize(event);
      if (!["directory", "backup", "restore"].includes(action)) throw new Error("maintenance");
      await maintenance(action);
    });
    ipcMain.handle("misaka:browser", event => shell.openExternal(authorize(event).origin));
    ipcMain.handle("misaka:directory", async event => {
      const service = authorize(event);
      const selection = await dialog.showOpenDialog(win, {
        title: t("选择项目目录","Choose a project folder","プロジェクトフォルダーを選択"), properties: ["openDirectory", "createDirectory"]
      });
      if (selection.canceled || !selection.filePaths[0] || service !== authorize(event)) return null;
      try { return await service.pickDirectory(selection.filePaths[0]); }
      catch {
        await dialog.showMessageBox(win, {
          type: "warning", message: t("无法使用这个项目目录","Cannot use this folder","このフォルダーは使用できません"),
          detail: t("请选择单独的本地文件夹，并检查读写权限。请避开整个用户目录、磁盘根目录和链接。","Choose a separate, writable local folder. Avoid the home directory, drive root and links.","書き込み可能な専用のローカルフォルダーを選択してください。ホームやドライブのルート、リンクは選べません。")
        });
        return null;
      }
    });
  }
  return {
    win,
    async status(message: string) {
      origin = undefined;
      splash = statusPage(message,t("zh-CN","en","ja"),t("加载中","Loading","読み込み中"));
      await win.loadURL(splash);
      if (!win.isVisible()) win.show();
    },
    async showApp(url: string) {
      origin = url;
      splash = undefined;
      await win.loadURL(url + "/");
    }
  };
}
