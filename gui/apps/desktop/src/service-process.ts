import { execFile, spawn } from "node:child_process";
import { promisify } from "node:util";
import { request } from "node:http";
import { isAbsolute, join } from "node:path";
import { setTimeout as delay } from "node:timers/promises";
import type { Readable } from "node:stream";
import type { VerifiedBundle } from "./bundle.js";

export interface ManagedService {
  readonly origin: string;
  readonly serverInstanceId: string;
  readonly exited: Promise<void>;
  getPairCode(): Promise<string>;
  pickDirectory(path: string): Promise<string>;
  activity(): Promise<number>;
  runningGoals?(): Promise<number>;
  stopAll(): Promise<number>;
  shutdown(): Promise<void>;
}

export function validateOrigin(value: unknown): string {
  if (typeof value !== "string" || !/^http:\/\/127\.0\.0\.1:[1-9]\d{0,4}$/.test(value)
      || new URL(value).origin !== value) throw new Error("origin");
  return value;
}

export function childEnvironment(bundle: VerifiedBundle, home: string, source = process.env, probe = false) {
  if (!isAbsolute(home)) throw new Error("home");
  const env: NodeJS.ProcessEnv = {
    MISAKA_HOME: home, PYTHONNOUSERSITE: "1", PYTHONSAFEPATH: "1",
    POWERSHELL_TELEMETRY_OPTOUT: "1", MISAKA_TELEMETRY: "0",
    PYTHONDONTWRITEBYTECODE: "1", PYTHONUTF8: "1"
  };
  for (const key of ["SYSTEMROOT", "WINDIR", "USERPROFILE", "HOME", "APPDATA", "LOCALAPPDATA",
    "COMSPEC", "PATHEXT", "TMP", "TEMP", "TMPDIR", "LANG", "LC_ALL", "TZ"]) {
    if (source[key]) env[key] = source[key];
  }
  // The local service resolves this reference only for its configured Step
  // gateway. Never expose the parent's environment through preload or IPC.
  if (source.MISAKA_OFFLINE === "1") env.MISAKA_OFFLINE = "1";
  if (probe) Object.assign(env, {
    MISAKA_OFFLINE: "1", HOME: home, USERPROFILE: home, APPDATA: join(home, "Roaming"),
    LOCALAPPDATA: join(home, "Local"), XDG_CONFIG_HOME: join(home, "config"), XDG_CACHE_HOME: join(home, "cache")
  });
  else if (source.STEP_5_API) env.STEP_5_API = source.STEP_5_API;
  // A shared editable venv can point to a different checkout. Pin the explicit
  // development root for the service and its workers, never inherit PYTHONPATH.
  if (!bundle.runtime && bundle.developmentSource === bundle.cwd) env.PYTHONPATH = bundle.cwd;
  const windowsHost = (bundle.platform ?? process.platform) === "win32";
  if (windowsHost) {
    env.MISAKA_DESKTOP_SERVICE = "1";
    if (source.ProgramFiles) env.ProgramFiles = source.ProgramFiles;
  }
  // A package uses the desktop's Secret Service, never the build or migration probe.
  if (!probe && (bundle.platform ?? process.platform) === "linux") {
    if (source.XDG_RUNTIME_DIR?.startsWith("/")) env.XDG_RUNTIME_DIR = source.XDG_RUNTIME_DIR;
    if (/^unix:(path=\/|abstract=)[^;\r\n]+$/.test(source.DBUS_SESSION_BUS_ADDRESS ?? ""))
      env.DBUS_SESSION_BUS_ADDRESS = source.DBUS_SESSION_BUS_ADDRESS;
  }
  if (bundle.runtime) {
    const prefix = join(bundle.runtime, "opt", "conda");
    const git = windowsHost ? join(prefix, "Library", "ucrt64") : prefix;
    env.GIT_EXEC_PATH = join(git, "libexec", "git-core");
    env.GIT_TEMPLATE_DIR = join(git, "share", "git-core", "templates");
    env.POPPLER_DATADIR = join(prefix, "share", "poppler");
    const tools = join(bundle.runtime, "tools");
    if (windowsHost) {
      const windows = source.SYSTEMROOT ?? source.WINDIR;
      if (!windows) throw new Error("system");
      env.PATH = [tools, join(windows, "System32"), windows].join(";");
    } else env.PATH = [tools, "/usr/bin", "/bin"].join(":");
  } else {
    env.PATH = source.PATH;
  }
  return env;
}

export async function probeBundledTools(bundle: VerifiedBundle, home: string) {
  if (!bundle.runtime) return;
  const env = childEnvironment(bundle, home, process.env, true);
  const run = promisify(execFile);
  const cli = join(bundle.runtime, "bin", bundle.platform === "win32" ? "misaka.exe" : "misaka");
  const result = await run(cli, ["--version"], { cwd: home, env, windowsHide: true, timeout: 30000, maxBuffer: 65536 });
  if (result.stdout.trim() !== bundle.agentVersion) throw new Error("CLI version mismatch");
  for (const name of ["git", "uv", "rg", "fd", "pdftotext"]) {
    const file = join(bundle.runtime, "tools", name + (bundle.platform === "win32" ? ".exe" : ""));
    const { stdout, stderr } = await run(file, [name === "pdftotext" ? "-v" : "--version"], {
      cwd: home, env, windowsHide: true, timeout: 15000, maxBuffer: 65536
    });
    if (name === "pdftotext" && !/poppler/i.test(stdout + stderr)) throw new Error("poppler");
  }
}

function firstLine(pipe: Readable, signal: AbortSignal): Promise<string> {
  return new Promise((resolve, reject) => {
    let text = "";
    const fail = () => finish();
    function read(chunk: Buffer) {
      text += chunk.toString("utf8");
      const end = text.indexOf("\n");
      if (end >= 0 && end <= 4096) finish(text.slice(0, end));
      else if (text.length > 4096) fail();
    }
    function finish(result?: string) {
      pipe.off("data", read).off("end", fail);
      pipe.resume(); // Drain without ever forwarding service output to the console.
      signal.removeEventListener("abort", fail);
      if (result) resolve(result);
      else reject(new Error("handshake"));
    }
    pipe.on("data", read).once("end", fail);
    signal.addEventListener("abort", fail, { once: true });
  });
}

type Json = Record<string, unknown>;

// A host and port, not an arbitrary URL. No proxies, redirects or shared
// credentials with the Chromium session. Only the shell can use this channel.
function managementRequest(origin: string, token: string, path: string, body?: Json, signal?: AbortSignal) {
  return new Promise<Json>((resolve, reject) => {
    const fail = () => reject(new Error("manager"));
    const req = request({
      hostname: "127.0.0.1", port: Number(new URL(origin).port), path, agent: false,
      method: body ? "POST" : "GET",
      headers: { Authorization: "Bearer " + token, Origin: origin, "Content-Type": "application/json" },
      signal: signal ?? AbortSignal.timeout(6000)
    }, res => {
      if (res.statusCode !== 200) { res.resume(); fail(); return; }
      let data = "";
      res.setEncoding("utf8");
      res.on("data", chunk => {
        data += chunk;
        if (data.length > 32768) { res.destroy(); fail(); }
      }).once("error", fail).once("end", () => {
        try {
          const result = JSON.parse(data);
          if (result && typeof result === "object" && !Array.isArray(result)) resolve(result);
          else fail();
        } catch { fail(); }
      });
    });
    req.once("error", fail);
    req.end(body ? JSON.stringify(body) : undefined);
  });
}

function privateCode(code: unknown): string {
  if (typeof code !== "string" || !/^[A-Za-z0-9_-]{43}$/.test(code)) throw new Error("code");
  return code;
}

export async function startManagedService(
  bundle: VerifiedBundle,
  options: { home: string; signal?: AbortSignal; timeoutMs?: number; probe?: boolean; stepApi?: string }
): Promise<ManagedService> {
  const timeout = AbortSignal.timeout(options.timeoutMs ?? 45000);
  const signal = options.signal ? AbortSignal.any([options.signal, timeout]) : timeout;
  signal.throwIfAborted();
  const args = [...bundle.prefix, "serve", "--desktop", "--ui-dir", bundle.uiDir, "--host", "127.0.0.1", "--port", "0"];
  const env = childEnvironment(bundle, options.home, process.env, options.probe);
  if (!options.probe && options.stepApi) env.STEP_5_API = options.stepApi;
  const child = spawn(bundle.program, args, {
    cwd: bundle.cwd, env, windowsHide: true,
    shell: false, stdio: ["pipe", "pipe", "ignore"]
  });
  let closed = false;
  let closing = false;
  const exited = new Promise<void>(resolve => {
    const end = () => { closed = true; resolve(); };
    child.once("error", end).once("exit", end);
  });
  child.stdin.on("error", () => {});
  child.stdout.on("error", () => {});
  async function shutdown() {
    closing = true;
    if (!child.stdin.writableEnded) child.stdin.end();
    await Promise.race([exited, delay(12000, undefined, { ref: false })]);
    if (!closed) { closing = false; throw new Error("shutdown"); }
  }
  try {
    const line = await firstLine(child.stdout, signal);
    const ready = JSON.parse(line);
    const origin = validateOrigin(ready.origin);
    const id = ready.serverInstanceId;
    const token = privateCode(ready.managerToken);
    let firstCode: string | undefined = privateCode(ready.pairCode);
    const issued = performance.now();
    const call = async (path: string, body?: Json, abort?: AbortSignal) => {
      if (closed || closing) throw new Error("offline");
      const reply = await managementRequest(origin, token, path, body, abort);
      if (closed || closing) throw new Error("offline");
      return reply;
    };
    const hello = await call("/api/hello", undefined, signal);
    if (typeof id !== "string" || !id || id !== hello.serverInstanceId
        || !Array.isArray(hello.apiMajors) || !hello.apiMajors.includes(1)
        || typeof hello.agentVersion !== "string" || !Array.isArray(hello.capabilities)
        || (bundle.agentVersion && bundle.agentVersion !== hello.agentVersion)) {
      throw new Error("incompatible");
    }
    const count = (reply: Json) => {
      if (reply.serverInstanceId !== id || typeof reply.active !== "number"
          || !Number.isSafeInteger(reply.active) || reply.active < 0) throw new Error("activity");
      return reply.active;
    };
    return {
      origin, serverInstanceId: id, exited, shutdown,
      async getPairCode() {
        if (closed || closing) throw new Error("offline");
        const code = firstCode;
        firstCode = undefined;
        if (code && performance.now() - issued < 90000) return code;
        return privateCode((await call("/api/v1/pair-code", { desktop: true })).code);
      },
      async pickDirectory(directory) {
        if (!isAbsolute(directory)) throw new Error("directory");
        const result = await call("/api/v1/workspaces/pick", { directory });
        if (typeof result.code !== "string" || !result.code) throw new Error("grant");
        return result.code;
      },
      async activity() { return count(await call("/api/v1/activity")); },
      async runningGoals() {
        const reply = await call("/api/v1/activity");
        const total = count(reply);
        const goals = reply.activeGoals;
        return typeof goals === "number" && Number.isSafeInteger(goals) && goals > 0 && goals <= total ? goals : 0;
      },
      async stopAll() {
        return count(await call("/api/v1/stop-all", { confirm: true, serverInstanceId: id }));
      }
    };
  } catch (error) {
    // The service has never been exposed to a client. Reap failed startups.
    child.stdin.end();
    if (!closed && child.pid) child.kill();
    await Promise.race([exited, delay(2000, undefined, { ref: false })]);
    if (!closed && child.pid) child.kill("SIGKILL");
    if (error instanceof Error && error.message === "incompatible") throw error;
    throw new Error(timeout.aborted ? "timeout" : "handshake");
  }
}
