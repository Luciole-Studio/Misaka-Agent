import { createHash, randomUUID } from "node:crypto";
import { lstatSync, readFileSync, realpathSync, renameSync, rmSync, writeFileSync } from "node:fs";
import { join } from "node:path";

type Codec = Pick<Electron.SafeStorage, "encryptString" | "decryptString">;
export function protectedStorage(storage: Electron.SafeStorage, platform: string): Codec | null {
  try {
    if (!storage.isEncryptionAvailable()) return null;
    if (platform === "linux" && !["gnome_libsecret", "kwallet", "kwallet5", "kwallet6"]
      .includes(storage.getSelectedStorageBackend())) return null;
    return storage;
  } catch { return null; }
}
type Rows = Record<string, string>;
const maxBytes = 4 * 1024 * 1024;
const uuid = /^[0-9a-f]{8}-(?:[0-9a-f]{4}-){3}[0-9a-f]{12}$/i;
const id = (s: unknown) => typeof s === "string" && /^[a-zA-Z0-9_-]{1,256}$/.test(s) && s.length !== 43;
const secret = /(?:\bBearer\s+\S+|\bsk-[\w-]{12,}|\b(?:STEP_5_API|api[_-]?key|authorization|managerToken)\s*["']?\s*[:=]|(?:^|[^\w-])[\w-]{43}(?![\w-]))/i;

// Only restore the user's selection. The Agent resolves the current method,
// digest and project permissions again before any request is sent.
function boundOptions(raw: unknown): boolean {
  if (!raw || typeof raw !== "object" || Array.isArray(raw)) return false;
  const choice = raw as Record<string,unknown>;
  const label = (v: unknown, max: number) =>
    typeof v === "string" && !!v.trim() && v.length <= max && !/[\x00-\x1f]/.test(v);
  if (!Object.keys(choice).every(k => ["deep","members","methods"].includes(k))
    || typeof choice.deep !== "boolean"
    || !Array.isArray(choice.members) || choice.members.length > 3 || !choice.members.every(v => label(v,128))
    || !Array.isArray(choice.methods) || choice.methods.length > 4) return false;
  return choice.methods.every(method => method && typeof method === "object" && !Array.isArray(method)
    && Object.keys(method).every(k => ["id","role","digest","title","version"].includes(k))
    && typeof method.id === "string" && method.id.length > 0 && method.id.length <= 256 && !/[\s\x00-\x1f\x7f]/.test(method.id) && !method.id.includes("..")
    && typeof method.digest === "string" && /^(?:[0-9a-f]{64}|sha256:[0-9a-f]{16,64})$/i.test(method.digest)
    && label(method.title,256) && label(method.version,64) && label(method.role,128));
}

const themeColorValue = /^(?:transparent|#[0-9a-f]{6}(?:[0-9a-f]{2})?)$/i;
function validTokenMap(raw: unknown): boolean {
  if (!raw || typeof raw !== "object" || Array.isArray(raw)) return false;
  const entries = Object.entries(raw as Record<string, unknown>);
  return entries.length <= 160 && entries.every(([k, v]) =>
    /^[a-z0-9-]{1,48}$/.test(k) && !["__proto__", "constructor", "prototype"].includes(k)
    && typeof v === "string" && themeColorValue.test(v)
  );
}

function validCustomTheme(raw: unknown): boolean {
  if (!raw || typeof raw !== "object" || Array.isArray(raw)) return false;
  const obj = raw as Record<string, unknown>;
  if (!Object.keys(obj).every(k => ["id", "label", "mode", "uiFont", "codeFont", "tokens"].includes(k))) return false;
  if (typeof obj.id !== "string" || !/^[a-z0-9][a-z0-9_-]{0,63}$/.test(obj.id)) return false;
  if (typeof obj.label !== "string" || !obj.label.trim() || obj.label.length > 80 || /[\x00-\x1f]/.test(obj.label)) return false;
  if (obj.mode !== "light" && obj.mode !== "dark") return false;
  if (obj.uiFont !== undefined && (typeof obj.uiFont !== "string" || !/^[a-z0-9-]{1,32}$/.test(obj.uiFont))) return false;
  if (obj.codeFont !== undefined && (typeof obj.codeFont !== "string" || !/^[a-z0-9-]{1,32}$/.test(obj.codeFont))) return false;
  const tokens = obj.tokens as Record<string, unknown> | undefined;
  return !!tokens && typeof tokens === "object" && !Array.isArray(tokens)
    && Object.keys(tokens).every(k => k === "light" || k === "dark")
    && validTokenMap(tokens.light) && validTokenMap(tokens.dark);
}

function valid(key: string, value: string): boolean {
  if (typeof key !== "string" || key.length > 540 || typeof value !== "string"
    || value.length > 32000 || secret.test(value)) return false;
  if (key === "misaka:theme") {
    return !value
      || /^(?:(?:codex|forest|claude)-)?(?:light|dark)$/.test(value)
      || /^ext:[a-z0-9][a-z0-9_-]{0,63}:(?:light|dark)$/.test(value);
  }
  if (key === "misaka:custom-theme") {
    return !value || validCustomTheme(JSON.parse(value));
  }
  if (key === "misaka:locale") return !value || ["zh-CN", "ja", "en", "system"].includes(value);
  if (key === "misaka:actionPins" && value) {
    const ids = JSON.parse(value);
    return Array.isArray(ids) && ids.length <= 64 && ids.every(v => typeof v === "string" && /^[\w.:-]{1,80}$/.test(v));
  }
  if (key === "misaka:skin" && value) {
    if (Buffer.byteLength(value) > 2048) return false;
    const meta = JSON.parse(value);
    return meta && typeof meta === "object" && !Array.isArray(meta)
      && Object.entries(meta).every(([k,v]) => /^\w{1,48}$/.test(k) && !["__proto__", "constructor", "prototype"].includes(k)
        && (v == null || typeof v === "boolean" || (typeof v === "number" && Number.isFinite(v))
          || (typeof v === "string" && v.length <= 160 && !/[:\/\\\0]/.test(v))));
  }
  if (!value && (key === "misaka:actionPins" || key === "misaka:skin")) return true;
  if (key === "misaka:density") return !value || ["compact", "standard", "comfortable"].includes(value);
  if (key === "misaka:sidebar") return !value || value === "open" || value === "closed";
  if (key === "misaka:workspace") return !value || id(value);
  if (key === "misaka:view") {
    if (!value) return true;
    const data = JSON.parse(value);
    return data && Object.keys(data).length === 2 && ["session", "study", "desk"].includes(data.kind) && id(data.id);
  }
  const parts = key.split(":");
  if (parts.length === 3 && parts[0] === "misaka" && parts[1] === "archive" && id(parts[2])) {
    if (!value) return true;
    const sessions = JSON.parse(value);
    return Array.isArray(sessions) && sessions.length <= 512 && sessions.every(id);
  }
  if ((parts.length === 2 && ["pending", "research"].includes(parts[0]!))
    || (parts.length === 3 && parts[0] === "research" && parts[1] === "run")) {
    return id(parts.at(-1)) && (!value || uuid.test(value));
  }
  if (parts.length !== 4 || !id(parts[1]) || !(
    (parts[2] === "home" && parts[3] === "") ||
    ((parts[2] === "session" || parts[2] === "study") && id(parts[3]))
  )) return false;
  if (parts[0] === "draft" || (parts[0] === "queue" && parts[2] === "session")) return true;
  if (parts[0] !== "choice" && !(parts[0] === "queuechoice" && parts[2] === "session")) return false;
  if (!value) return true;
  const data = JSON.parse(value);
  return data && Object.keys(data).every(k => k === "mode" || k === "sourceIds" || k === "options")
    && (data.options === undefined || boundOptions(data.options))
    && (data.mode === undefined || ["extract", "input", "research"].includes(data.mode))
    && Array.isArray(data.sourceIds) && data.sourceIds.length <= 12 && data.sourceIds.every(id);
}

export function workspaceFile(directory: string, home: string) {
  const canonical = realpathSync.native(home);
  const profile = process.platform === "win32" ? canonical.toLowerCase() : canonical;
  const hash = createHash("sha256").update(profile).digest("hex");
  return join(directory, "workspace-" + hash + ".bin");
}

// No paths or storage namespace are chosen by the renderer. One shell owns
// the file and processes changes serially. On Windows SafeStorage uses DPAPI.
export class DesktopState {
  private readonly file: string;
  private rows: Rows = {};
  constructor(directory: string, home: string, private codec?: Codec | null) {
    this.file = workspaceFile(directory, home);
    if (codec === null) return; // Packaged, but no secure key store. Never downgrade an existing file.
    try {
      const stat = lstatSync(this.file);
      if (!stat.isFile() || stat.nlink !== 1 || stat.size > 2 * maxBytes) return;
      const bytes = readFileSync(this.file);
      const raw = JSON.parse(codec ? codec.decryptString(bytes) : bytes.toString("utf8"));
      const entries = Object.entries<string>(raw);
      // An unsupported preference must not discard unrelated drafts on upgrade.
      if (entries.length <= 512) this.rows = Object.fromEntries(entries.filter(([k, v]) => {
        try { return valid(k, v); } catch { return false; }
      }));
    } catch { /* A missing, incompatible or corrupt cache must not block startup. */ }
  }

  load(): Rows { return { ...this.rows }; }

  save(key: string, value: string) {
    const invalid = new Error("此项无法保存在本机草稿中。");
    try { if (!valid(key, value)) throw invalid; } catch { throw invalid; }
    const next = this.load();
    if (value) next[key] = value;
    else delete next[key];
    const text = JSON.stringify(next);
    if (Object.keys(next).length > 512 || Buffer.byteLength(text) > maxBytes) throw invalid;
    if (this.codec === null) { this.rows = next; return; }
    const temp = this.file + "." + randomUUID() + ".tmp";
    try {
      const bytes = this.codec ? this.codec.encryptString(text) : Buffer.from(text);
      writeFileSync(temp, bytes, { flag: "wx", mode: 0o600, flush: true });
      renameSync(temp, this.file);
      this.rows = next;
    } catch {
      try { rmSync(temp, { force: true }); } catch {}
      throw new Error("无法保存本机草稿。");
    }
  }
}
