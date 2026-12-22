import { createHash, createPublicKey, randomUUID, verify } from "node:crypto";
import {
  createReadStream,
  createWriteStream,
  lstatSync,
  mkdirSync,
  readFileSync,
  renameSync,
  writeFileSync
} from "node:fs";
import { join } from "node:path";
import { Transform } from "node:stream";
import { pipeline } from "node:stream/promises";

export const repository = "Luciole-Studio/Misaka-Agent";
export const releasePage = "https://github.com/" + repository + "/releases";
export type Channel = "stable" | "pilot";
type Mode = "daily" | "manual" | "exit";
type Phase =
  | "idle"
  | "checking"
  | "available"
  | "current"
  | "downloading"
  | "ready"
  | "unverified"
  | "failed";
export interface UpdateOptions {
  channel: Channel;
  version: string;
  platform: string;
  arch: string;
  portable: boolean;
  publicKey: string;
}
interface Asset {
  name: string;
  bytes: number;
  sha256: string;
}
interface Candidate {
  version: string;
  asset: Asset;
  tag: string;
}
const semver = /^(?:0|[1-9]\d{0,5})\.(?:0|[1-9]\d{0,5})\.(?:0|[1-9]\d{0,5})$/;
const day = 24 * 60 * 60 * 1000;
export function compare(a: string, b: string) {
  if (!semver.test(a) || !semver.test(b)) throw new Error("version");
  const other = b.split(".").map(Number);
  for (const [i, x] of a.split(".").entries()) {
    const diff = Number(x) - other[i]!;
    if (diff) return diff;
  }
  return 0;
}

function prefix(channel: Channel) {
  return channel === "pilot" ? "desktop-pilot-v" : "desktop-v";
}
export function latest(rows: unknown, options: UpdateOptions) {
  if (!Array.isArray(rows)) throw new Error("release-index");
  let version = options.version;
  const start = prefix(options.channel);
  for (const row of rows) {
    if (
      !row ||
      row.draft !== false ||
      row.prerelease !== (options.channel === "pilot") ||
      typeof row.tag_name !== "string" ||
      !row.tag_name.startsWith(start)
    )
      continue;
    const v = row.tag_name.slice(start.length);
    if (semver.test(v) && compare(v, version) > 0) version = v;
  }
  return version;
}

const windows = {
  platform: "win32", arch: "x64", manifest: "desktop-manifest.json",
  signature: "authenticode", formats: ["windows-x64-Setup.exe"]
};
const linux = {
  platform: "linux", arch: "x64", manifest: "desktop-manifest-linux-x64.json",
  signature: "ed25519-manifest", formats: ["linux-x64.deb", "linux-x64.AppImage"]
};
const mac = {
  platform: "darwin", arch: "arm64", manifest: "desktop-manifest-macos-arm64.json",
  signature: "developer-id-notarized", formats: ["macos-arm64.dmg"]
};

// Keep one allowlist for the signing job and all update clients. A missing
// companion file must fail verification even on a different operating system.
export function releaseTargets(profile: unknown, channel: Channel) {
  if (channel !== "stable" && channel !== "pilot") throw new Error("channel");
  if (profile === "all") return [windows, linux, mac];
  if (channel === "stable" && profile === "windows-linux") return [windows, linux];
  if (channel === "stable" && profile === "linux") return [linux];
  throw new Error("platform selection");
}

function exactFields(value: unknown, fields: string[]) {
  return typeof value === "object" && value !== null && !Array.isArray(value) &&
    Object.keys(value).length === fields.length && fields.every(name => Object.hasOwn(value, name));
}

function digest(value: unknown) {
  return typeof value === "string" && /^[0-9a-f]{64}$/.test(value);
}

// Authenticate the original bytes before considering any URL, version or filename.
export function verifiedFeed(envelope: unknown, options: UpdateOptions) {
  const { message, signature } = envelope as { message: string; signature: string };
  if (typeof message !== "string" || typeof signature !== "string" || !options.publicKey)
    throw new Error("untrusted");
  const key = createPublicKey({ key: Buffer.from(options.publicKey, "base64"), format: "der", type: "spki" });
  const data = Buffer.from(message, "base64");
  const proof = Buffer.from(signature, "base64");
  if (
    key.asymmetricKeyType !== "ed25519" || data.length > 64 * 1024 ||
    message !== data.toString("base64") || signature !== proof.toString("base64") ||
    !verify(null, data, key, proof)
  )
    throw new Error("signature");
  const feed = JSON.parse(data.toString("utf8"));
  const fields = ["schema", "repository", "channel", "apiMajor", "version", "agentCommit",
    "guiCommit", "agentVersion", "assets"];
  if (feed.schema === 2) fields.push("profile", "manifests");
  if (
    !exactFields(feed, fields) ||
    feed.repository !== repository ||
    feed.channel !== options.channel ||
    typeof feed.version !== "string" || compare(feed.version, options.version) <= 0 ||
    typeof feed.agentVersion !== "string" || !semver.test(feed.agentVersion) ||
    (feed.schema !== 1 && feed.schema !== 2) ||
    feed.apiMajor !== 1 ||
    !Array.isArray(feed.assets) ||
    typeof feed.agentCommit !== "string" || !/^(?!0{40})[a-f0-9]{40}$/.test(feed.agentCommit) ||
    typeof feed.guiCommit !== "string" || !/^(?!0{40})[a-f0-9]{40}$/.test(feed.guiCommit)
  )
    throw new Error("incompatible");
  // Schema 1 only represented the complete three-platform release.
  const profile = feed.schema === 1 ? "all" : feed.profile;
  const targets = releaseTargets(profile, feed.channel);
  if (feed.schema === 2) {
    if (profile === "all" || !exactFields(feed.manifests, targets.map(t => t.manifest)))
      throw new Error("manifest selection");
    for (const t of targets) {
      const record = feed.manifests[t.manifest];
      if (!exactFields(record, ["signature", "sha256"]) ||
          record.signature !== t.signature || !digest(record.sha256))
        throw new Error("manifest signature");
    }
  }
  const start = "Misaka-Desktop-" + feed.version + "-";
  const expected = new Set(targets.flatMap(t => t.formats.map(format => start + format)));
  for (const asset of feed.assets) {
    if (!exactFields(asset, ["name", "bytes", "sha256"]) || !expected.delete(asset.name) ||
        !Number.isSafeInteger(asset.bytes) || asset.bytes < 1 || asset.bytes > 4 * 1024 ** 3 ||
        !digest(asset.sha256))
      throw new Error("asset");
  }
  if (expected.size) throw new Error("missing release asset");
  const platform = targets.find(t => t.platform === options.platform && t.arch === options.arch);
  if (!platform) throw new Error("platform excluded from this release");
  return { feed, profile, platform };
}

export function signedUpdate(envelope: unknown, options: UpdateOptions, version: string): Candidate {
  const { feed, platform } = verifiedFeed(envelope, options);
  if (feed.version !== version) throw new Error("incompatible");
  const suffix = platform.formats[options.portable ? 1 : 0];
  if (!suffix) throw new Error("unsupported package format");
  const name = "Misaka-Desktop-" + version + "-" + suffix;
  const asset = feed.assets.find((item: Asset) => item.name === name);
  return { version, asset, tag: prefix(options.channel) + version };
}
const hosts = new Set([
  "github.com",
  "api.github.com",
  "release-assets.githubusercontent.com",
  "objects.githubusercontent.com"
]);
async function request(url: string, limit: number, signal: AbortSignal) {
  for (let i = 0; i <= 3; i++) {
    const target = new URL(url);
    if (
      target.protocol !== "https:" ||
      target.port ||
      target.username ||
      target.password ||
      !hosts.has(target.hostname)
    )
      throw new Error("origin");
    const r = await fetch(target, {
      signal,
      redirect: "manual",
      credentials: "omit",
      headers: { "User-Agent": "Misaka-Desktop" }
    });
    if (r.status >= 300 && r.status < 400 && r.headers.get("location")) {
      await r.body?.cancel();
      url = new URL(r.headers.get("location")!, target).href;
      continue;
    }
    if (!r.ok || !r.body || Number(r.headers.get("content-length")) > limit) {
      await r.body?.cancel();
      throw new Error("download");
    }
    return r.body;
  }
  throw new Error("redirect");
}

async function json(url: string, signal: AbortSignal) {
  const limit = 1024 * 1024;
  const body = await request(url, limit, AbortSignal.any([signal, AbortSignal.timeout(20000)]));
  const chunks: Buffer[] = [];
  let bytes = 0;
  for await (const data of body) {
    bytes += data.length;
    if (bytes > limit) throw new Error("index too large");
    chunks.push(Buffer.from(data));
  }
  return JSON.parse(Buffer.concat(chunks).toString("utf8"));
}

export async function validateLocal(path: string, asset: Asset) {
  const info = lstatSync(path);
  if (!info.isFile() || info.nlink !== 1 || info.size !== asset.bytes) throw new Error("size");
  const hash = createHash("sha256");
  for await (const chunk of createReadStream(path)) hash.update(chunk);
  if (hash.digest("hex") !== asset.sha256) throw new Error("digest");
}

export class DesktopUpdater {
  private mode: Mode = "daily";
  private network = false;
  private checked = 0;
  private phase: Phase = "idle";
  private version = "";
  private entry?: Candidate;
  private file = "";
  private received = 0;
  private working?: AbortController;
  private readonly prefs: string;
  constructor(
    readonly root: string,
    readonly options: UpdateOptions,
    private readonly onReady: (version: string, ready: boolean) => void,
    private readonly readJSON = json,
    private readonly stream = request
  ) {
    this.prefs = join(root, "settings-" + options.channel + ".json");
    try {
      const config = JSON.parse(readFileSync(this.prefs, "utf8"));
      if (["manual", "daily", "exit"].includes(config.mode)) this.mode = config.mode;
      if (this.mode === "exit" && !options.publicKey) this.mode = "daily";
      if (Number.isSafeInteger(config.checked) && config.checked <= Date.now()) this.checked = config.checked;
    } catch {
      /* First launch. */
    }
  }
  status() {
    return {
      mode: this.mode,
      channel: this.options.channel,
      current: this.options.version,
      verified: !!this.options.publicKey,
      checked: this.checked,
      phase: this.phase,
      available: this.version,
      network: this.network,
      received: this.received,
      bytes: this.entry?.asset.bytes ?? 0
    };
  }
  private save() {
    mkdirSync(this.root, { recursive: true, mode: 0o700 });
    if (!lstatSync(this.root).isDirectory()) throw new Error("cache");
    const temp = this.prefs + "." + randomUUID();
    writeFileSync(temp, JSON.stringify({ mode: this.mode, checked: this.checked }), {
      flag: "wx",
      flush: true,
      mode: 0o600
    });
    renameSync(temp, this.prefs);
  }
  setNetwork(allowed: boolean) {
    this.network = allowed;
    if (!allowed) this.working?.abort();
  }
  setMode(value: string) {
    if (value !== "manual" && value !== "daily" && value !== "exit") throw new Error("mode");
    if (value === "exit" && !this.options.publicKey) throw new Error("trust");
    const old = this.mode;
    this.mode = value;
    try {
      this.save();
    } catch (e) {
      this.mode = old;
      throw e;
    }
    if (value === "manual") this.working?.abort();
  }
  async due() {
    if (
      this.network &&
      this.mode !== "manual" &&
      !this.working &&
      this.phase !== "ready" &&
      Date.now() - this.checked >= day
    )
      await this.check(true);
  }
  async check(automatic = false) {
    if (!this.network || this.working || this.phase === "ready") return;
    const operation = (this.working = new AbortController());
    this.phase = "checking";
    this.version = "";
    this.entry = undefined;
    this.received = 0;
    this.file = "";
    try {
      this.checked = Date.now();
      this.save();
      const rows = await this.readJSON(
        "https://api.github.com/repos/" + repository + "/releases?per_page=30",
        operation.signal
      );
      operation.signal.throwIfAborted();
      const version = latest(rows, this.options);
      if (version === this.options.version) {
        this.phase = "current";
        return;
      }
      if (!this.options.publicKey) this.phase = "unverified";
      else {
        const tag = prefix(this.options.channel) + version;
        const envelope = await this.readJSON(
          releasePage + "/download/" + tag + "/desktop-update.json",
          operation.signal
        );
        operation.signal.throwIfAborted();
        this.entry = signedUpdate(envelope, this.options, version);
        this.phase = "available";
      }
      this.version = version;
    } catch {
      this.phase = "failed";
      return;
    } finally {
      this.working = undefined;
    }
    if (automatic) {
      if (this.mode === "exit" && this.entry) await this.download();
      this.onReady(this.version, this.status().phase === "ready");
    }
  }
  async download() {
    const c = this.entry;
    if (!c || !this.network || this.working || this.phase === "ready") return;
    const operation = (this.working = new AbortController());
    this.phase = "downloading";
    this.received = 0;
    try {
      const dir = join(this.root, c.asset.sha256);
      mkdirSync(dir, { recursive: true, mode: 0o700 });
      if (!lstatSync(dir).isDirectory()) throw new Error("cache");
      const path = join(dir, c.asset.name);
      if (lstatSync(path, { throwIfNoEntry: false })) {
        try {
          await validateLocal(path, c.asset);
        } catch {
          // Do not execute or overwrite a damaged download. Keep it separately and allow a fresh retry.
          renameSync(path, path + "." + randomUUID() + ".invalid");
          throw new Error("cached-digest");
        }
      } else {
        const signal = AbortSignal.any([operation.signal, AbortSignal.timeout(20 * 60 * 1000)]);
        const body = await this.stream(
          releasePage + "/download/" + c.tag + "/" + c.asset.name,
          c.asset.bytes,
          signal
        );
        const temp = path + "." + randomUUID() + ".part";
        const meter = new Transform({
          transform: (chunk, _encoding, callback) => {
            this.received += chunk.length;
            if (this.received > c.asset.bytes) callback(new Error("size"));
            else callback(null, chunk);
          }
        });
        await pipeline(body, meter, createWriteStream(temp, { flags: "wx", mode: 0o600 }), { signal });
        await validateLocal(temp, c.asset);
        signal.throwIfAborted();
        renameSync(temp, path);
      }
      operation.signal.throwIfAborted();
      this.file = path;
      this.received = c.asset.bytes;
      this.phase = "ready";
    } catch {
      this.phase = "failed";
    } finally {
      this.working = undefined;
    }
  }
  downloaded() {
    return this.phase === "ready" ? this.entry?.asset : undefined;
  }
  rejectInstaller() {
    this.phase = "failed";
    this.file = "";
    this.entry = undefined;
    if (this.mode === "exit") {
      this.mode = "daily";
      // A failed persistence operation must not trap the user in the failed installer.
      try { this.save(); } catch { /* Next launch will check the feed again. */ }
    }
  }
  async installer(automatic = false, verifyNative?: (path: string) => Promise<void>) {
    if (
      !this.entry ||
      !this.file ||
      this.phase !== "ready" ||
      !this.network ||
      (automatic && this.mode !== "exit")
    )
      return;
    try {
      await validateLocal(this.file, this.entry.asset);
      await verifyNative?.(this.file);
    } catch (e) {
      this.rejectInstaller();
      throw e;
    }
    return this.file;
  }
}
