import { execFile } from "node:child_process";
import { randomUUID } from "node:crypto";
import { copyFileSync, existsSync, lstatSync, mkdirSync, mkdtempSync, readdirSync, readFileSync,
  renameSync, unlinkSync, writeFileSync } from "node:fs";
import { cp, lstat, rm } from "node:fs/promises";
import { dirname, join, relative } from "node:path";
import { promisify } from "node:util";
import type { VerifiedBundle } from "./bundle.js";
import { childEnvironment } from "./service-process.js";
import { workspaceFile } from "./state.js";

const build = /^[0-9a-f]{64}$/;
const archive = /^\d{13}-[0-9a-f]{8}-(?:[0-9a-f]{4}-){3}[0-9a-f]{12}-(?:legacy|[0-9a-f]{64})$/;
const marker = "desktop-build";

interface Upgrade<T> {
  migrate(source: string, candidate: string): Promise<void>;
  start(): Promise<T>;
  stop?(started: T): Promise<void>;
  confirmRestore(): Promise<boolean>;
}

function readSmall(path: string) {
  const stat = lstatSync(path);
  if (!stat.isFile() || stat.nlink !== 1 || stat.size > 1024) throw new Error("profile");
  return readFileSync(path, "utf8");
}

function revision(home: string) {
  if (!lstatSync(home).isDirectory()) throw new Error("profile");
  const path = join(home, marker);
  if (!existsSync(path)) return "legacy";
  const id = readSmall(path);
  if (!build.test(id)) throw new Error("profile");
  return id;
}

// The native singleton owns the profile. Only a rollback journal with a local
// snapshot name may select a directory. Never execute a saved program path.
function recover(home: string, backups: string, journal: string) {
  if (!existsSync(journal)) return;
  const { name, next } = JSON.parse(readSmall(journal));
  if (typeof name !== "string" || !archive.test(name) || typeof next !== "string" || !build.test(next))
    throw new Error("profile");
  const saved = join(backups, name);
  if (existsSync(saved)) {
    if (!name.endsWith("-" + revision(saved))) throw new Error("profile");
    if (existsSync(home)) {
      if (revision(home) !== next) throw new Error("profile");
      renameSync(home, join(backups, "interrupted-" + randomUUID()));
    }
    renameSync(saved, home);
  } else if (!existsSync(home) || !name.endsWith("-" + revision(home))) {
    throw new Error("profile");
  }
  unlinkSync(journal);
}

const secretPath = /^(?:profiles\/(?:sisters\/)?[^/]+\/)?(?:credentials|\.env)$/i;

async function copyProfile(source: string, candidate: string, manual = false) {
  await cp(source, candidate, {
    recursive: true, force: false, errorOnExist: true, preserveTimestamps: true,
    async filter(path) {
      if (path === join(source, "run") || path === join(source, marker)) return false;
      if (manual && secretPath.test(relative(source, path).replaceAll("\\", "/"))) return false;
      const stat = await lstat(path);
      if (!stat.isDirectory() && !(stat.isFile() && stat.nlink === 1)) throw new Error("profile");
      return true;
    }
  });
}

async function preserveLogins(source: string, candidate: string) {
  async function visit(folder: string, target: string) {
    if (!lstatSync(folder).isDirectory() || !lstatSync(target).isDirectory()) throw new Error("profile");
    for (const name of readdirSync(folder)) {
      if (name.toLowerCase() === "credentials" || name.toLowerCase() === ".env")
        await copyProfile(join(folder, name), join(target, name));
    }
  }
  await visit(source, candidate);
  for (const relativeDir of ["profiles", "profiles/sisters"]) {
    const folder = join(source, relativeDir);
    const copied = join(candidate, relativeDir);
    if (!existsSync(folder) || !existsSync(copied)) continue;
    if (!lstatSync(folder).isDirectory() || !lstatSync(copied).isDirectory()) throw new Error("profile");
    for (const name of readdirSync(folder)) {
      if (name === "sisters" && relativeDir === "profiles") continue;
      if (lstatSync(join(folder,name)).isDirectory() && existsSync(join(copied,name)))
        await visit(join(folder,name),join(copied,name));
    }
  }
}

function snapshots(home: string) {
  const folder = join(dirname(home), "manual-backups");
  mkdirSync(folder, { recursive: true, mode: 0o700 });
  if (!lstatSync(folder).isDirectory()) throw new Error("profile");
  return folder;
}

export function latestSnapshot(home: string) {
  const current = revision(home);
  return readdirSync(snapshots(home)).filter(name => archive.test(name) && name.endsWith("-" + current)).sort().at(-1);
}

export async function backupProfile(home: string, check: (source: string, candidate: string) => Promise<void>) {
  const current = revision(home);
  if (current === "legacy") throw new Error("profile");
  const folder = snapshots(home);
  const candidate = join(folder, ".staging-" + randomUUID());
  await copyProfile(home, candidate, true);
  await check(home, candidate);
  writeFileSync(join(candidate, marker), current, { mode: 0o600, flag: "wx", flush: true });
  const name = Date.now() + "-" + randomUUID() + "-" + current;
  renameSync(candidate, join(folder, name));
  return name;
}

export async function openVersion<T>(home: string, next: string, operations: Upgrade<T>, restoreName?: string): Promise<T> {
  if (!build.test(next)) throw new Error("profile");
  const root = dirname(home);
  const backups = join(root, "profile-backups");
  const journal = join(root, "profile-switch.json");
  mkdirSync(backups, { recursive: true, mode: 0o700 });
  if (!lstatSync(backups).isDirectory()) throw new Error("profile");
  recover(home, backups, journal);
  if (!existsSync(home)) {
    mkdirSync(home, { mode: 0o700 });
    writeFileSync(join(home, marker), next, { mode: 0o600, flag: "wx", flush: true });
  }
  const previous = revision(home);
  if (previous === next && !restoreName) return operations.start();
  if (restoreName && (!archive.test(restoreName) || !restoreName.endsWith("-" + next)
      || previous !== next)) throw new Error("profile");

  const matching = restoreName ?? readdirSync(backups).filter(name => archive.test(name) && name.endsWith("-" + next)).sort().at(-1);
  const source = matching ? join(restoreName ? snapshots(home) : backups, matching) : home;
  if (matching && (revision(source) !== next || !await operations.confirmRestore())) throw new Error("restore");
  const staging = mkdtempSync(join(root, "profile-stage-"));
  const candidate = join(staging, "next");
  try {
    // Keep the original intact throughout migration. Never import links,
    // sockets or locks from another installation into a new profile.
    // Rolling back to a different build must not re-enable credentials
    // from a historical profile or pair new credentials with an old endpoint.
    await copyProfile(source, candidate, !!matching);
    // Restoring documents cannot restore a removed credential.
    if (restoreName) await preserveLogins(home, candidate);
    if (previous === "legacy" && !matching) {
      const old = workspaceFile(root, home);
      if (existsSync(old)) {
        const info = lstatSync(old);
        if (info.isFile() && info.nlink === 1 && info.size < 8 * 1024 * 1024)
          copyFileSync(old, workspaceFile(candidate, home));
      }
    }
    await operations.migrate(source, candidate);
    writeFileSync(join(candidate, marker), next, { mode: 0o600, flag: "wx", flush: true });
    const name = Date.now() + "-" + randomUUID() + "-" + previous;
    const pending = join(staging, "journal");
    writeFileSync(pending, JSON.stringify({ name, next }), { mode: 0o600, flag: "wx", flush: true });
    renameSync(pending, journal);
    try {
      renameSync(home, join(backups, name));
      renameSync(candidate, home);
      const started = await operations.start();
      try { unlinkSync(journal); } catch (error) {
        await operations.stop?.(started);
        throw error;
      }
      return started;
    } catch (error) {
      recover(home, backups, journal);
      throw error;
    }
  } finally {
    // candidate is a private, generated sibling. A renamed live profile is
    // never removed, even on an interrupted start.
    await rm(staging, { force: true, recursive: true, maxRetries: 3 }).catch(() => {});
  }
}

export async function migrateProfile(bundle: VerifiedBundle, home: string, source: string, candidate: string) {
  // Read the fixed helper from app.asar. Arguments never pass through a shell.
  const helper = readFileSync(join(__dirname, "../build/migrate-profile.py"), "utf8");
  try {
    await promisify(execFile)(bundle.program, ["-I", "-B", "-c", helper, home, source, candidate], {
      cwd: bundle.cwd, env: childEnvironment(bundle, candidate, process.env, true),
      timeout: 120000, windowsHide: true, maxBuffer: 65536
    });
  } catch { throw new Error("migration"); }
}
