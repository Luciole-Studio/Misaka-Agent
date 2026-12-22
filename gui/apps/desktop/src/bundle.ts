import { createHash } from "node:crypto";
import { closeSync, lstatSync, openSync, readFileSync, readdirSync, readSync, statSync } from "node:fs";
import { delimiter, isAbsolute, join } from "node:path";

export interface VerifiedBundle {
  developmentSource?: string;
  program: string;
  prefix: string[];
  cwd: string;
  uiDir: string;
  agentVersion?: string;
  runtime?: string;
  platform?: string;
  buildId?: string;
}

interface Source {
  guiVersion: string;
  guiCommit: string;
  agentVersion: string;
  agentCommit: string;
}

function validateSource(source: Source) {
  const full = /^(?!0{40}$)[0-9a-f]{40}$/;
  const version = /^\d+\.\d+\.\d+$/;
  if ([source.agentCommit, source.guiCommit, source.guiVersion, source.agentVersion]
      .some(s => typeof s !== "string")) throw new Error("source");
  if (!full.test(source.guiCommit) || !full.test(source.agentCommit)
      || !version.test(source.guiVersion) || !version.test(source.agentVersion)) {
    throw new Error("source");
  }
}

// Hash both names and contents. Never follow links, junctions or special files.
// Use UTF-8 and slash separators on every host, including the cross-build host.
export function treeSha256(root: string): string {
  const digest = createHash("sha256");
  function visit(path: string, relative: string) {
    if (!lstatSync(path).isDirectory()) throw new Error("directory");
    const entries = readdirSync(path, { withFileTypes: true });
    entries.sort((a, b) => a.name < b.name ? -1 : a.name > b.name ? 1 : 0);
    for (const entry of entries) {
      if (/^(?:\.env.*|\.git|\.misaka|\.npmrc|\.ssh|\.aws|auth\.json|mcp-auth\.json|workspaces\.db|MisakaHome|desktop-profile|settings\.json|models\.json|secrets\.json|\.netrc|id_rsa|id_ed25519)$/i.test(entry.name)
        || !relative && /^(?:credentials|state|logs|userData)$/i.test(entry.name)) throw new Error("private");
      const file = join(path, entry.name);
      const name = relative + entry.name;
      if (entry.isDirectory()) {
        visit(file, name + "/");
      } else if (entry.isFile() && !entry.isSymbolicLink()) {
        const hash = createHash("sha256").update(readFileSync(file)).digest();
        digest.update(name).update("\0").update(hash);
      } else {
        throw new Error("link");
      }
    }
  }
  visit(root, "");
  return digest.digest("hex");
}

// Accept only the native pairs in the release plan. The launcher never executes
// an arbitrary string from the manifest, even if both digests happen to match.
export function desktopLayout(platform: string, arch: string, stable = false) {
  if (!((platform === "win32" || platform === "linux") && arch === "x64")
    && !(platform === "darwin" && arch === "arm64")) throw new Error("incompatible");
  return {
    platform, arch, python: platform === "win32" ? "python/python.exe" : "python/bin/python3",
    tools: "tools", signature: stable
      ? (platform === "darwin" ? "developer-id-notarized" : platform === "win32" ? "authenticode" : "ed25519-manifest")
      : (platform === "darwin" ? "adhoc-internal" : "unsigned-internal")
  };
}

export function createManifest({ agent, web, platform = process.platform, arch = process.arch,
  guiVersion, guiCommit, agentVersion, agentCommit, stable = false }: Source & {
    agent: string; web: string; platform?: string; arch?: string; stable?: boolean;
  }) {
  const source = { guiVersion, guiCommit, agentVersion, agentCommit };
  validateSource(source);
  return {
    ...source, schema: 2, ...desktopLayout(platform, arch, stable),
    apiMajor: 1, runtimeSha256: treeSha256(agent), webSha256: treeSha256(web)
  };
}

function checkExecutable(file: string, platform: string) {
  const info = lstatSync(file);
  if (!info.isFile() || (platform !== "win32" && process.platform !== "win32" && !(info.mode & 0o111))) {
    throw new Error("executable");
  }
  const fd = openSync(file, "r");
  try {
    const header = Buffer.alloc(64);
    if (readSync(fd, header, 0, header.length, 0) !== header.length) throw new Error("header");
    if (platform === "win32") {
      const pe = Buffer.alloc(6);
      if (header.toString("ascii", 0, 2) === "MZ" && readSync(fd, pe, 0, 6, header.readUInt32LE(60)) === 6
        && pe.readUInt32LE(0) === 0x4550 && pe.readUInt16LE(4) === 0x8664) return;
    } else if (platform === "linux") {
      if (header.readUInt32LE(0) === 0x464c457f && header[4] === 2 && header[5] === 1
          && [2, 3].includes(header.readUInt16LE(16)) && header.readUInt16LE(18) === 62) return;
    } else if (header.readUInt32LE(0) === 0xfeedfacf && header.readUInt32LE(4) === 0x0100000c
               && header.readUInt32LE(12) === 2) return;
    throw new Error("architecture");
  } finally { closeSync(fd); }
}

export interface Verification {
  stable?: boolean;
  resources: string;
  manifest: ReturnType<typeof createManifest>;
  guiVersion: string;
  platform: string;
  arch: string;
}

export function verifyBundle({ resources, manifest, guiVersion, platform, arch, stable = false }: Verification): VerifiedBundle {
  validateSource(manifest);
  const layout = desktopLayout(platform, arch, stable);
  const fields = new Set([...Object.keys(layout), "schema", "apiMajor", "guiVersion", "guiCommit",
    "agentVersion", "agentCommit", "runtimeSha256", "webSha256"]);
  if (manifest.schema !== 2 || manifest.apiMajor !== 1 || manifest.guiVersion !== guiVersion
    || Object.keys(manifest).some(key => !fields.has(key))
    || Object.entries(layout).some(([key, value]) => manifest[key as keyof typeof manifest] !== value)) {
    throw new Error("incompatible");
  }
  const runtime = join(resources, "agent");
  const uiDir = join(resources, "web");
  const program = join(runtime, layout.python);
  if (!lstatSync(join(uiDir, "index.html")).isFile()
      || treeSha256(runtime) !== manifest.runtimeSha256 || treeSha256(uiDir) !== manifest.webSha256) {
    throw new Error("integrity");
  }
  checkExecutable(program, platform);
  for (const name of ["git", "pdftotext", "uv", "rg", "fd"]) {
    checkExecutable(join(runtime, layout.tools, name + (platform === "win32" ? ".exe" : "")), platform);
  }
  // Launch the bundled interpreter directly. This preserves the private stdio
  // pipes on Windows and avoids a second console and an orphaned grandchild.
  return {
    program, prefix: ["-s", "-P", "-B", "-m", "misaka"], cwd: runtime,
    uiDir, runtime, platform, agentVersion: manifest.agentVersion,
    buildId: createHash("sha256").update(JSON.stringify(manifest)).digest("hex")
  };
}

export function developmentBundle(root: string, uiDir: string): VerifiedBundle {
  if (!isAbsolute(root) || root.includes(delimiter) || !isAbsolute(uiDir)) throw new Error("development");
  const program = process.env.MISAKA_DEV_PYTHON ??
    join(root, ".venv", process.platform === "win32" ? "Scripts/python.exe" : "bin/python");
  if (!isAbsolute(program) || !statSync(program).isFile() || !statSync(join(uiDir, "index.html")).isFile()) {
    throw new Error("development");
  }
  return { program, prefix: ["-s", "-B", "-m", "misaka"], cwd: root, uiDir, developmentSource: root };
}
