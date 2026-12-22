import { app, dialog, shell, type BrowserWindow } from "electron";
import { execFile } from "node:child_process";
import { constants, readFileSync } from "node:fs";
import { chmod, copyFile } from "node:fs/promises";
import { basename, dirname, join } from "node:path";
import { promisify } from "node:util";
import { DesktopUpdater, releasePage, validateLocal } from "./update-source.js";

const run = promisify(execFile);
export type NativeText = (zh: string, en: string, ja: string) => string;

async function verifyNative(file: string) {
  if (process.platform === "win32") {
    const root = process.env.SystemRoot;
    if (!root) throw new Error("windows");
    await run(
      join(root, "System32", "WindowsPowerShell", "v1.0", "powershell.exe"),
      [
        "-NoProfile",
        "-NonInteractive",
        "-Command",
        "$s = Get-AuthenticodeSignature -LiteralPath $env:MISAKA_SETUP; if($s.Status -ne 'Valid' -or !$s.TimeStamperCertificate){exit 1}"
      ],
      { windowsHide: true, timeout: 60000, env: { SystemRoot: root, WINDIR: root, MISAKA_SETUP: file } }
    );
  } else if (process.platform === "darwin") {
    await run(
      "/usr/sbin/spctl",
      ["--assess", "--type", "open", "--context", "context:primary-signature", file],
      { timeout: 60000 }
    );
  }
}

// Release options come from the packaged ASAR, never from a renderer or a user URL.
export class UpdateCenter {
  private readonly source: DesktopUpdater;
  private readonly signature = app.isPackaged
    ? JSON.parse(readFileSync(join(__dirname, "bundle.json"), "utf8")).signature
    : "development";
  private readonly disabled = !app.isPackaged || process.env.MISAKA_OFFLINE === "1";
  private readonly timer: ReturnType<typeof setInterval>;
  private pending?: (saved: boolean) => void;
  constructor(
    private readonly win: BrowserWindow,
    private readonly t: NativeText,
    private readonly close: () => Promise<void>
  ) {
    const config = app.isPackaged
      ? JSON.parse(readFileSync(join(app.getAppPath(), "package.json"), "utf8")).misakaRelease
      : null;
    this.source = new DesktopUpdater(
      join(app.getPath("userData"), "desktop-updates"),
      {
        version: app.getVersion(),
        channel: config?.channel === "stable" ? "stable" : "pilot",
        platform: process.platform,
        arch: process.arch,
        portable: process.platform === "linux" && !!process.env.APPIMAGE,
        publicKey: config?.publicKey ?? ""
      },
      (v, ready) => {
        void this.notify(v, ready).catch(() => {});
      }
    );
    this.timer = setInterval(() => void this.source.due(), 60 * 60 * 1000);
    this.timer.unref();
    win.once("closed", () => {
      clearInterval(this.timer);
      this.source.setNetwork(false);
    });
  }
  pause() {
    this.source.setNetwork(false);
  }
  async action(action: string, value?: string) {
    const updates = this.source;
    switch (action) {
      case "status":
        break;
      case "network":
        updates.setNetwork(!this.disabled && value === "on");
        void updates.due();
        break;
      case "mode":
        updates.setMode(value ?? "");
        void updates.due();
        break;
      case "page":
        if (!updates.status().network) throw new Error("offline");
        await shell.openExternal(releasePage);
        break;
      case "check":
        await updates.check();
        break;
      case "download":
        await updates.download();
        break;
      case "install":
        await this.close();
        break;
      case "flushed":
        this.pending?.(value === "yes");
        break;
      default:
        throw new Error("update");
    }
    return { ...updates.status(), signature: this.signature, platform: process.platform, arch: process.arch };
  }
  private async notify(version: string, ready: boolean) {
    if (this.win.isDestroyed() || !this.source.status().network) return;
    const t = this.t;
    await dialog.showMessageBox(this.win, {
      message: "Misaka " + version,
      detail: ready
        ? t(
            "下载已校验。空闲退出时将打开安装程序。",
            "Verified. The installer will open on idle exit.",
            "検証済みです。処理終了後、アプリ終了時にインストーラを開きます。"
          )
        : t(
            "请到设置中的“数据与维护”查看更新。",
            "See Data and maintenance in Settings for details.",
            "設定のデータと保守で更新を確認できます。"
          )
    });
  }
  async fromMenu() {
    await this.source.check();
    const info = this.source.status(),
      t = this.t;
    if (info.network && info.available && info.phase !== "failed") {
      return this.notify(info.available, info.phase === "ready");
    }
    await dialog.showMessageBox(this.win, {
      message: "Misaka " + info.current,
      detail: !info.network
        ? t("当前未启用联网检查。", "Network checks disabled.", "ネットワーク確認は無効です。")
        : info.phase === "current"
          ? t("当前通道没有更高版本。", "No newer release found.", "このチャンネルに更新はありません。")
          : t(
              "请在数据与维护中查看更新状态。",
              "Check Data and maintenance for update status.",
              "データと保守で更新を確認してください。"
            )
    });
  }
  private async flush() {
    return new Promise<boolean>((resolve) => {
      const timer = setTimeout(() => this.pending?.(false), 8000);
      this.pending = (saved) => {
        clearTimeout(timer);
        this.pending = undefined;
        resolve(saved);
      };
      this.win.webContents.send("misaka:flush-before-update");
    });
  }
  async prepare(manual: boolean, canSave: boolean) {
    const info = this.source.status();
    if (!info.network || info.phase !== "ready" || (!manual && info.mode !== "exit")) return;
    if (!canSave) {
      this.source.setMode("daily");
      throw new Error("unsaved");
    }
    if (manual) {
      const t = this.t;
      const { response } = await dialog.showMessageBox(this.win, {
        message: "Misaka " + info.available,
        detail: t(
          "请保存所有窗口的修改。退出后将打开本机安装程序或已验证的新版本。",
          "Save changes in every window. The installer or verified new version opens after exit.",
          "すべての変更を保存してください。終了時にインストーラまたは検証済みの新版を開きます。"
        ),
        buttons: [
          t("取消", "Cancel", "キャンセル"),
          t("退出并安装", "Quit and install", "終了してインストール")
        ],
        cancelId: 0,
        defaultId: 0
      });
      if (response !== 1) return;
    }
    let file: string | undefined;
    try {
      file = await this.source.installer(!manual, this.source.options.channel === "stable" ? verifyNative : undefined);
    } catch {
      await dialog.showMessageBox(this.win, {
        type: "warning",
        message: this.t("更新校验未通过，已取消安装。","Update verification failed. Installation cancelled.","更新の検証に失敗したため、インストールを中止しました。"),
        detail: this.t("当前版本未改变。可正常退出，稍后再检查更新。","Your version is unchanged. You can quit and check again later.","現行版は維持されます。終了後に再確認できます。")
      });
      return;
    }
    if (!file) return;
    if (!(await this.flush())) {
      this.source.setMode("daily");
      throw new Error("unsaved");
    }
    return file;
  }
  async install(file: string) {
    try { await this.openInstaller(file); }
    catch (error) {
      this.source.rejectInstaller();
      throw error;
    }
  }
  private async openInstaller(file: string) {
    if ((await this.source.installer()) !== file) throw new Error("update");
    if (process.platform === "linux" && process.env.APPIMAGE && file.endsWith(".AppImage")) {
      const dest = join(dirname(process.env.APPIMAGE), basename(file));
      const asset = this.source.downloaded();
      if (!asset) throw new Error("update");
      try {
        await copyFile(file, dest, constants.COPYFILE_EXCL);
      } catch (e) {
        if ((e as NodeJS.ErrnoException).code !== "EEXIST") throw e;
      }
      await validateLocal(dest, asset);
      await chmod(dest, 0o755);
      app.relaunch({ execPath: dest, args: [] });
    } else if (await shell.openPath(file)) throw new Error("installer");
  }
}
