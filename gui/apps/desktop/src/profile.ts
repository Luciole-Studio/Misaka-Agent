import type { App } from "electron";
import { existsSync, readFileSync, writeFileSync, watchFile, unwatchFile, utimesSync, unlinkSync } from "node:fs";
import { isAbsolute, join } from "node:path";

export function selectProfile(packaged: boolean, userData: string, developmentHome?: string): string {
  // The internal build must not trigger migrations in an existing CLI profile.
  if (packaged) return join(userData, "MisakaHome");
  if (!developmentHome || !isAbsolute(developmentHome)) throw new Error("home");
  return developmentHome;
}

export function singleInstance(app: App, reveal: () => void) {
  if (app.isPackaged || process.platform !== "linux" || process.env.MISAKA_DEV_FILE_LOCK !== "1") {
    app.on("second-instance", reveal);
    return app.requestSingleInstanceLock();
  }
  // Restricted Linux CI runners may deny AF_UNIX, which aborts Chromium's
  // native singleton before it can return an error. Never used in packages.
  const file = join(app.getPath("userData"), "desktop.pid");
  if (existsSync(file)) {
    const pid = Number(readFileSync(file, "utf8"));
    try {
      if (Number.isSafeInteger(pid) && pid > 0) process.kill(pid, 0);
      utimesSync(file, new Date(), new Date());
      return false;
    } catch (error) {
      if ((error as NodeJS.ErrnoException).code !== "ESRCH") return false;
      unlinkSync(file);
    }
  }
  try { writeFileSync(file, String(process.pid), { flag: "wx", mode: 0o600 }); }
  catch { return false; }
  watchFile(file, { interval: 200 }, reveal);
  app.on("quit", () => { unwatchFile(file); try { unlinkSync(file); } catch {} });
  return true;
}
