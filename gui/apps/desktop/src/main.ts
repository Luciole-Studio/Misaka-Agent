import { app, dialog, Menu, safeStorage, shell, Tray } from "electron";
import { mkdirSync, mkdtempSync, readFileSync, rmSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { isAbsolute, join, resolve } from "node:path";
import { Worker } from "node:worker_threads";
import { developmentBundle, verifyBundle, type VerifiedBundle } from "./bundle.js";
import { diagnosticText, localizedGuidance, type Stage } from "./diagnostics.js";
import { requestExit } from "./lifecycle.js";
import { selectProfile, singleInstance } from "./profile.js";
import { probeBundledTools, startManagedService, validateOrigin, type ManagedService } from "./service-process.js";
import { DesktopState, protectedStorage } from "./state.js";
import { backupProfile, latestSnapshot, migrateProfile, openVersion } from "./upgrade.js";
import { UpdateCenter } from "./update-center.js";
import { createWindow, icon } from "./window.js";

app.setName("Misaka");
if (app.isPackaged && process.platform === "linux" && app.commandLine.hasSwitch("no-sandbox")) {
  console.error("Misaka requires the Chromium sandbox.");
  app.exit(2);
}
const guiVersion = app.isPackaged
  ? JSON.parse(readFileSync(join(app.getAppPath(), "package.json"), "utf8")).misakaGuiVersion
  : app.getVersion();
app.setAppUserModelId("studio.luciole.misaka.desktop");
const probe = process.argv.includes("--misaka-verify-install");
const external = !app.isPackaged && !probe ? process.env.MISAKA_DEV_ORIGIN : undefined;
// Remove the key from the environment before creating Chromium renderers,
// diagnostic workers or a system browser. Only the owned service receives it.
const stepApi = !probe && !external ? process.env.STEP_5_API : undefined;
delete process.env.STEP_5_API;
const probeDir = probe ? mkdtempSync(join(tmpdir(), "misaka-check-")) : undefined;
const testHome = !app.isPackaged ? process.env.MISAKA_HOME : undefined;
if (probeDir || !app.isPackaged) {
  const home = probeDir ?? testHome;
  if (!home || !isAbsolute(home)) {
    console.error("Development mode requires an absolute, isolated MISAKA_HOME.");
    app.exit(2);
  } else {
    const profile = join(home, "desktop-profile");
    mkdirSync(profile, { recursive: true, mode: 0o700 });
    app.setPath("userData", profile);
  }
}

let service: ManagedService | undefined;
let opening: Promise<ManagedService> | undefined;
let state: DesktopState | undefined;
let view: ReturnType<typeof createWindow> | undefined;
let tray: Tray | undefined;
let starting = false;
let closing = false;
let quitting = false;
let reporting = false;
const cancellation = new AbortController();
let updates: UpdateCenter | undefined;
let durable = false;
let activeLocale = "system";
const locale = () => t("zh-CN","en","ja");
const stableRelease = app.isPackaged &&
  JSON.parse(readFileSync(join(app.getAppPath(), "package.json"), "utf8")).misakaRelease?.channel === "stable";
function t(zh: string, en: string, ja: string) {
  const language = activeLocale === "system" ? app.getLocale() : activeLocale;
  return language.startsWith("en") ? en : language.startsWith("ja") ? ja : zh;
}

async function loadBundle(): Promise<VerifiedBundle> {
  if (!app.isPackaged) {
    return developmentBundle(process.env.MISAKA_DEV_AGENT_DIR ?? resolve(__dirname, "../../../.."),
      process.env.MISAKA_DEV_UI_DIR ?? resolve(__dirname, "../../web/dist"));
  }
  const input = {
    resources: process.resourcesPath, guiVersion,
    stable: stableRelease,
    manifest: JSON.parse(readFileSync(join(__dirname, "bundle.json"), "utf8")),
    platform: process.platform, arch: process.arch
  };
  if (input.manifest.guiVersion !== app.getVersion()) throw new Error("integrity");
  // The runtime may contain tens of thousands of files. Keep the splash responsive.
  return new Promise((resolve, reject) => {
    const worker = new Worker(join(__dirname, "verify-worker.js"), { workerData: input });
    worker.once("message", resolve);
    worker.once("error", error => {
      // Some Electron builds don't resolve worker entrypoints inside asar.
      if ((error as NodeJS.ErrnoException).code !== "MODULE_NOT_FOUND") return reject(error);
      try { resolve(verifyBundle(input)); } catch { reject(new Error("integrity")); }
    });
    worker.once("exit", code => { if (code !== 0) reject(new Error("integrity")); });
  });
}

// Installer mode must never touch user profiles, launch a model or update app shortcuts.
async function verifyInstall(root: string) {
  let ok = false;
  let child: ManagedService | undefined;
  try {
    const bundle = await loadBundle();
    await probeBundledTools(bundle, root);
    child = await startManagedService(bundle, { home: join(root, "agent"), probe: true });
    const response = await fetch(child.origin + "/", { redirect: "error", signal: AbortSignal.timeout(8000) });
    ok = response.ok && (await response.text()).length > 0 && (await child.activity()) === 0;
  } catch { ok = false; }
  finally {
    try { await child?.shutdown(); } catch { ok = false; }
    try { rmSync(root, { recursive: true, force: true }); } catch { /* Windows may retain a Chromium lock until exit. */ }
    app.exit(ok ? 0 : 1);
  }
}

function reveal() {
  const win = view?.win;
  if (!win || win.isDestroyed()) return;
  if (win.isMinimized()) win.restore();
  win.show();
  win.focus();
}

function background() {
  if (!tray) {
    tray = new Tray(icon().resize({ width: 24, height: 24 }));
    tray.setToolTip(t("Misaka · 任务在后台运行","Misaka · Tasks running in background","Misaka · バックグラウンドで実行中"));
    tray.setContextMenu(Menu.buildFromTemplate([
      { label: t("打开 Misaka","Show Misaka","Misaka を表示"), click: reveal },
      { label: t("退出…","Quit…","終了…"), click: () => void closeApp() }
    ]));
    tray.on("click", reveal);
  }
  view?.win.hide();
}

async function closeApp(manualUpdate = false, windowOnly = false) {
  if (closing || quitting) return;
  closing = true;
  try {
    if (!service && opening) {
      cancellation.abort();
      await opening.catch(() => {});
    }
    const owned = service;
    let installer: string | undefined;
    if (owned && view) {
      if (windowOnly && owned.runningGoals && (await owned.runningGoals()) > 0) {
        background();
        return;
      }
      if (manualUpdate || updates) {
        const idle = (await owned.activity()) === 0;
        if (manualUpdate && !idle) {
          await dialog.showMessageBox(view.win, { message: t("请先完成正在运行的任务。","Please finish active tasks first.","実行中のタスクを先に完了してください。") });
          return;
        }
        if (idle) installer = await updates?.prepare(manualUpdate, durable);
        if (manualUpdate && !installer) return;
      }
      if (installer && await owned.activity() !== 0) return;

      const result = await requestExit(owned, async active => {
        if (installer) return "cancel";
        const { response } = await dialog.showMessageBox(view!.win, {
          type: "question", message: t("仍有 "+active+" 项任务在运行",active+" active tasks",active+" 件のタスクが実行中です"),
          detail: t("留在后台时，可通过系统托盘或重新打开 Misaka 返回。停止并退出会同时影响浏览器里的任务。","Return via the tray or reopen Misaka. Stopping also ends browser tasks.","トレイまたは Misaka を開いて戻れます。停止するとブラウザの処理も終了します。"),
          buttons: [t("留在后台","Keep in background","バックグラウンドで続行"), t("停止任务并退出","Stop and quit","停止して終了"), t("返回","Back","戻る")], defaultId: 2, cancelId: 2
        });
        return response === 0 ? "background" : response === 1 ? "stop" : "cancel";
      });
      if (result === "cancel") { reveal(); return; }
      if (result === "background") { background(); return; }
      if (result === "unconfirmed" || service !== owned) throw new Error("busy");
    }
    await owned?.shutdown();
    if (installer) {
      try { await updates!.install(installer); }
      catch {
        service = undefined;
        state = undefined;
        closing = false;
        await dialog.showMessageBox({type:"warning", message:t("更新未能启动，保留当前版本。","Update did not start. Keeping your version.","更新を開始できません。現行版は維持されます。")});
        await boot();
        return;
      }
    }
    cancellation.abort();
    quitting = true;
    tray?.destroy();
    app.quit();
  } catch {
    reveal();
    await dialog.showMessageBox({ type: "warning", title: "Misaka", message: localizedGuidance(locale()).shutdown });
  } finally { closing = false; }
}

async function saveDiagnostics(stage: Stage) {
  const { filePath } = await dialog.showSaveDialog({
    title: t("导出诊断信息","Export diagnostics","診断情報を書き出す"), defaultPath: "Misaka-diagnostics.json",
    filters: [{ name: t("诊断报告","Diagnostic report","診断レポート"), extensions: ["json"] }], properties: ["showOverwriteConfirmation"]
  });
  if (!filePath) return;
  try { writeFileSync(filePath, diagnosticText(stage, guiVersion, locale(), stableRelease), { mode: 0o600 }); }
  catch { dialog.showErrorBox("Misaka", t("无法保存诊断，请尝试其他位置。","Could not save. Try a different location.","保存できません。別の場所をお試しください。")); }
}

async function recover(stage: Stage) {
  if (reporting || closing || quitting || !view) return;
  reporting = true;
  reveal();
  try {
    await view.status(localizedGuidance(locale())[stage]).catch(() => {});
    while (!quitting) {
      const { response } = await dialog.showMessageBox(view.win, {
        type: "warning", message: localizedGuidance(locale())[stage],
        detail: t("诊断只记录启动阶段、平台和版本，不包含个人路径、凭据或研究内容。","Only startup stage, platform and version are recorded. No paths, credentials or research content.","起動段階、環境とバージョンのみを記録します。個人のパス、認証情報、研究内容は含みません。"),
        buttons: [t("重试","Retry","再試行"), t("导出诊断","Export diagnostics","診断情報を書き出す"), t("退出","Quit","終了")], defaultId: 0, cancelId: 2
      });
      if (response === 0) break;
      if (response === 1) await saveDiagnostics(stage);
      if (response === 2) { await closeApp(); if (quitting) return; }
    }
  } finally { reporting = false; }
  if (!quitting) await boot();
}

async function boot(restoreName?: string) {
  if (starting || reporting || closing || quitting || !view) return;
  starting = true;
  let stage: Stage = "window";
  try {
    updates?.pause();
    await view.status(t("正在核对本机文件…","Checking local files…","ファイルを確認しています…"));
    if (external) {
      await view.showApp(validateOrigin(external));
      return;
    }
    if (!service) {
      stage = "integrity";
      const bundle = await loadBundle();
      const home = selectProfile(app.isPackaged, app.getPath("userData"), testHome);
      const start = async () => {
        cancellation.signal.throwIfAborted();
        stage = "boot";
        await view!.status(t("正在启动本机研究服务…","Starting the local research service…","ローカル研究サービスを起動しています…"));
        return startManagedService(bundle, { home, signal: cancellation.signal, stepApi });
      };
      stage = "migration";
      opening = bundle.buildId ? openVersion(home, bundle.buildId, {
        start, stop: owned => owned.shutdown(),
        async confirmRestore() {
          if (restoreName) return true;
          const { response } = await dialog.showMessageBox(view!.win, {
            type: "question", message: t("打开与这个版本配套的历史数据？","Open the matching backup for this version?","このバージョンと対応するデータを開きますか？"),
            detail: t("当前数据将另存为备份。两个版本的草稿不会自动合并。恢复后仅可本机阅读，模型和工具需要重新核对授权。选择取消会退出本次启动。","Current data will be backed up. Drafts remain separate. Restoring enables local reading only. Review permissions before using models or tools. Cancel to quit.","現在のデータを保存します。下書きは自動統合されません。復元後はローカル閲覧のみ可能です。モデルとツールの権限を再確認してください。キャンセルすると終了します。"),
            buttons: [t("取消","Cancel","キャンセル"), t("备份当前数据并恢复","Back up and restore","バックアップして復元")], defaultId: 0, cancelId: 0
          });
          return response === 1;
        },
        async migrate(source, candidate) {
          await view!.status(t("正在副本中核对项目和研究记录…","Verifying a copy of projects and studies…","プロジェクトと研究記録のコピーを確認しています…"));
          cancellation.signal.throwIfAborted();
          await migrateProfile(bundle, home, source, candidate);
          cancellation.signal.throwIfAborted();
          const check = await startManagedService(bundle, { home: candidate, probe: true, signal: cancellation.signal });
          try {
            if (await check.activity() !== 0) throw new Error("migration");
          } finally { await check.shutdown(); }
          cancellation.signal.throwIfAborted();
        }
      }, restoreName) : start();
      const owned = await opening;
      service = owned;
      void owned.exited.then(() => {
        if (service !== owned) return;
        service = undefined;
        state = undefined;
        if (!closing && !quitting) void recover("offline");
      });
      const codec = app.isPackaged || process.platform === "win32"
        ? protectedStorage(safeStorage, process.platform) : undefined;
      state = new DesktopState(app.isPackaged ? home : app.getPath("userData"), home, codec);
      durable = codec !== null;
      if (codec === null) {
        await dialog.showMessageBox(view.win, { type: "warning", message: t("系统密钥存储不可用","System key storage unavailable","システムの鍵ストアが利用できません"),
          detail: t("本次未发送的草稿、排队内容和界面偏好仅保存在内存中，退出后会丢失。请先另存草稿，解锁系统密钥存储后重启。已有加密文件仍会保留。","Unsent drafts, queued items and preferences are in memory only and will be lost on exit. Save your work, unlock the system key store and restart. Existing encrypted files are retained.","未送信の下書き、送信待ちの内容と設定はメモリ上にあり、終了時に失われます。別途保存し、鍵ストアを解除して再起動してください。既存の暗号化ファイルは保持されます。")
        });
      }
    }
    stage = "window";
    await view.showApp(service.origin);
    return;
  } catch (error) {
    if (error instanceof Error && error.message === "restore") {
      await closeApp();
      return;
    }
    if (error instanceof Error && (error.message === "incompatible" || error.message === "timeout")) {
      stage = error.message;
    }
  } finally { starting = false; opening = undefined; }
  await recover(stage);
}

async function maintenance(action: "directory" | "backup" | "restore") {
  if (starting || reporting || closing || quitting || !view || !service) throw new Error("busy");
  const home = selectProfile(app.isPackaged, app.getPath("userData"), testHome);
  if (action === "directory") {
    if (await shell.openPath(home)) throw new Error("directory");
    return;
  }
  if (!app.isPackaged) {
    await dialog.showMessageBox(view.win, { message: t("请使用已安装的应用进行整机备份和恢复。","Use the installed application for backup and restore.","インストール版でバックアップと復元を行ってください。") });
    return;
  }
  const restore = action === "restore";
  const name = restore ? latestSnapshot(home) : undefined;
  if (restore && !name) {
    await dialog.showMessageBox(view.win, {message: t("还没有与当前版本配套的手动备份。","No manual backup for this version.","このバージョンの手動バックアップがありません。")});
    return;
  }
  const owned = service;
  let restart = false;
  closing = true;
  try {
    const result = await dialog.showMessageBox(view.win, {
      type: "question", defaultId: 0, cancelId: 0,
      buttons: [t("取消","Cancel","キャンセル"), restore ? t("备份当前数据并恢复","Back up and restore","バックアップして復元") : t("保存备份","Save backup","バックアップを保存")],
      message: restore ? t("恢复 ","Restore ","復元しますか？ ") + new Date(Number(name!.slice(0,13))).toLocaleString(t("zh-CN","en","ja")) + t(" 的备份？","?","") : t("在此电脑上创建数据备份？","Back up on this computer?","この端末にバックアップを作成しますか？"),
      detail: t("请先保存修改并关闭配对浏览器。工作台将重新启动。备份不包含外部目录和服务凭据。","Save your work and close paired browsers. Misaka will restart. External folders and credentials are excluded. ","変更を保存し、接続中のブラウザを閉じてください。Misaka を再起動します。外部フォルダーや認証情報は含みません。") +
        (restore ? t("恢复后默认仅本机阅读，请重新核对模型、项目授权和费用。","Local reading only after restore. Review models, permissions and costs.","復元後はローカル閲覧のみ可能です。モデル、権限、費用を再確認してください。") : "")
    });
    if (result.response !== 1) return;
    if (service !== owned || await owned.activity() !== 0) {
      await dialog.showMessageBox(view.win, {message: t("请先结束运行中的任务。","Finish active tasks first.","実行中のタスクを先に完了してください。")});
      return;
    }
    const bundle = await loadBundle();
    await view.status(t("正在关闭工作台并核对本机数据…","Closing the workspace and checking local data…","ワークスペースを閉じてデータを確認しています…"));
    await owned.shutdown();
    service = undefined;
    state = undefined;
    restart = true;
    if (!restore) {
      await backupProfile(home, (source,candidate)=>migrateProfile(bundle,home,source,candidate));
      await dialog.showMessageBox(view.win, {message:t("已核对并保存本机备份。可通过数据与维护恢复。","Backup verified and saved. Restore in Data and maintenance.","バックアップを確認し保存しました。データと保守から復元できます。")});
    }
  } catch {
    await dialog.showMessageBox(view.win, {type:"warning",message:t("本次数据维护未完成，请核对可用空间和工作台状态。","Maintenance failed. Check available storage and workspace status.","処理を完了できません。空き容量と動作状況を確認してください。")});
  } finally {
    closing = false;
    if (restart || !service) await boot(restart ? name : undefined);
    else if (view && !view.win.webContents.getURL().startsWith(service.origin + "/")) await view.showApp(service.origin);
  }
}

function applyLocale(value?: string) {
  const next = value || "system";
  if (!["zh-CN","ja","en","system"].includes(next) || next === activeLocale) return;
  activeLocale = next;
  menu();
  // A locale ID alone is safe to read even before the research profile is available.
  try { writeFileSync(join(app.getPath("userData"),"desktop-locale"),next,{mode:0o600}); } catch {}
}
function launch() {
  try {
    const saved=readFileSync(join(app.getPath("userData"),"desktop-locale"),"utf8");
    if (["zh-CN","ja","en","system"].includes(saved)) activeLocale=saved;
  } catch {}
  view = createWindow(Boolean(external), () => service, () => state, maintenance, {
    updates: async (action, value) => {
      if (action === "language") { applyLocale(value); return; }
      return updates?.action(action, value);
    },
    t,
    profile: () => selectProfile(app.isPackaged, app.getPath("userData"), testHome),
    locale: applyLocale
  });
  if (!external) updates = new UpdateCenter(view.win, t, () => closeApp(true));
  view.win.on("close", event => {
    if (!quitting) { event.preventDefault(); void closeApp(false, true); }
  });
  view.win.webContents.on("render-process-gone", () => void recover("window"));
  app.on("before-quit", event => {
    if (!quitting) { event.preventDefault(); void closeApp(); }
  });
  app.on("activate", reveal);
  menu();
  void boot();
}

function menu() {
  Menu.setApplicationMenu(Menu.buildFromTemplate([
    { label: "Misaka", submenu: [
      { label: t("重新载入界面","Reload","再読み込み"), accelerator: "CmdOrCtrl+R", click: () => void boot() },
      { type: "separator" },
      { label: t("退出…","Quit…","終了…"), accelerator: "CmdOrCtrl+Q", click: () => void closeApp() }
    ] },
    { label: t("编辑","Edit","編集"), submenu: [
      { label: t("撤销","Undo","元に戻す"), role: "undo" }, { label: t("重做","Redo","やり直す"), role: "redo" }, { type: "separator" },
      { label: t("剪切","Cut","切り取り"), role: "cut" }, { label: t("复制","Copy","コピー"), role: "copy" }, { label: t("粘贴","Paste","貼り付け"), role: "paste" },
      { label: t("全选","Select all","すべて選択"), role: "selectAll" }
    ] },
    { label: t("显示","View","表示"), submenu: [
      { label: t("放大","Zoom in","拡大"), role: "zoomIn" }, { label: t("缩小","Zoom out","縮小"), role: "zoomOut" },
      { label: t("实际大小","Actual size","実際のサイズ"), role: "resetZoom" }, { label: t("全屏","Full screen","フルスクリーン"), role: "togglefullscreen" }
    ] },
    { label: t("帮助","Help","ヘルプ"), submenu: [
      { label: t("检查桌面更新","Check for updates","更新を確認"), click: () => void updates?.fromMenu() },
      { label: t("关于 Misaka","About Misaka","Misaka について"), click: () => void dialog.showMessageBox({
        message: "Misaka " + guiVersion, detail: t("本机服务接口 v1 · 更新前请核对来源和签名。","Local API v1 · Verify publisher and signature before updating.","ローカル API v1 · 更新前に発行元と署名をご確認ください。")
      }) }
    ] }
  ]));
}

if (probeDir) {
  void app.whenReady().then(() => verifyInstall(probeDir));
} else if (singleInstance(app, reveal)) {
  void app.whenReady().then(launch);
} else {
  app.exit(0);
}
