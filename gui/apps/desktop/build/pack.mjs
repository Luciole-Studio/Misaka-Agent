import { createHash } from "node:crypto";
import { execFileSync } from "node:child_process";
import { cpSync, existsSync, mkdirSync, readdirSync, readFileSync, rmSync, writeFileSync } from "node:fs";
import { createRequire } from "node:module";
import { basename, isAbsolute, join, resolve } from "node:path";
import { signExecutable, notarize, signRuntime, verifyIdentities } from "./signatures.mjs";
import { build, Platform, Arch } from "electron-builder";
import { createManifest, desktopLayout, verifyBundle } from "../dist/bundle.js";

const require = createRequire(import.meta.url);
const metadata = require("../package.json");
const env = process.env;
delete env.STEP_5_API;
const { arch, platform } = process;
const stable = env.MISAKA_DISTRIBUTION === "stable";
const publicKey = env.MISAKA_UPDATE_PUBLIC_KEY || "";
const layout = desktopLayout(platform, arch, stable);
verifyIdentities(stable, platform, publicKey);
const planned = env.MISAKA_DESKTOP_LAYOUT && JSON.parse(env.MISAKA_DESKTOP_LAYOUT);
if ((process.argv[2] && process.argv[2] !== platform)
    || (planned && Object.entries(layout).some(([key, value]) => planned[key] !== value))) {
  throw new Error("The desktop plan must match the native build host");
}
const windows = platform === "win32";
const mac = platform === "darwin";
let agent = env.MISAKA_BUNDLE_DIR;
const web = resolve("../web/dist");
const output = env.MISAKA_OUTPUT_DIR;
if (!agent || !isAbsolute(agent) || !output || !isAbsolute(output)) {
  throw new Error("MISAKA_BUNDLE_DIR and MISAKA_OUTPUT_DIR must be absolute paths");
}
const version = metadata.version;
if (env.MISAKA_DESKTOP_VERSION && env.MISAKA_DESKTOP_VERSION !== version)
  throw new Error("Desktop version mismatch");
if (stable && (mac || windows)) {
  // Signing changes executable bytes. Protect the original pinned runtime.
  const copy = join(env.HOME,"signed-agent");
  cpSync(agent,copy,{recursive:true,force:false,errorOnExist:true});
  agent=copy;
  if (windows) signExecutable(join(agent, "bin", "misaka.exe"));
  else signRuntime(agent);
}
const guiCommit = execFileSync("git", ["rev-parse", "HEAD"], { encoding: "utf8" }).trim();
if (env.MISAKA_GUI_COMMIT && env.MISAKA_GUI_COMMIT !== guiCommit) {
  throw new Error("GUI revision differs from expected commit");
}
const manifest = createManifest({
  agent, web, guiVersion: metadata.version, guiCommit,
  agentVersion: env.MISAKA_AGENT_VERSION, agentCommit: env.MISAKA_AGENT_COMMIT, stable
});
const target = join(output, `Misaka-Desktop-${version}-windows-x64-Setup.exe`);
if (existsSync(output) && readdirSync(output).length) throw new Error("Choose an empty output directory to preserve previous builds");
const encoded = JSON.stringify(manifest, null, 2) + "\n";
const slot = createHash("sha256").update(encoded).digest("hex").slice(0, 12);
mkdirSync(output, { recursive: true });
writeFileSync("dist/bundle.json", encoded, "utf8");

const config = {
  extends: resolve("electron-builder.yml"),
  extraMetadata: { version, misakaGuiVersion: metadata.version, misakaRelease: {
    channel: stable ? "stable" : "pilot", publicKey
  }},
  directories: { output },
  artifactName: `Misaka-Desktop-${version}-${mac ? "macos-arm64" : "linux-x64"}.\${ext}`,
  // Copy before signing and before generating the DMG, deb and AppImage. File
  // globs for extraResources can silently omit modules or bundle notices.
  afterPack({ appOutDir, packager }) {
    const resources = packager.getResourcesDir(appOutDir);
    if (planned && resolve(resources) !== resolve(output, planned.unpacked, planned.resources)) {
      throw new Error("Unexpected native output layout");
    }
    rmSync(join(resources, "default_app.asar"), { force: true });
    for (const [from, to] of [[agent, "agent"], [web, "web"]]) {
      cpSync(from, join(resources, to), { recursive: true, errorOnExist: true, force: false });
    }
    for (const name of ["LICENSE", "NOTICE", "docs/provenance.md", "THIRD_PARTY_NOTICES.md"]) {
      cpSync(resolve("../..", name), join(resources, "notices", basename(name)));
    }
    verifyBundle({ manifest, resources, guiVersion: metadata.version, platform, arch, stable });
  }
};
if (windows) delete config.artifactName;
if (stable && mac) {
  config.mac = { identity: env.MISAKA_APPLE_IDENTITY.replace(/^Developer ID Application: /,""), hardenedRuntime: true, notarize: false,
    signIgnore: ["/Contents/Resources/agent/"] };
  config.afterSign = ({ appOutDir }) => notarize(join(appOutDir, "Misaka.app"));
}
// Optional air-gapped build. A cache hit must match the pinned Electron npm package.
if (env.MISAKA_ELECTRON_ZIP) {
  const name = `electron-v${metadata.devDependencies.electron}-${platform}-${arch}.zip`;
  const archive = env.MISAKA_ELECTRON_ZIP;
  const expected = require("electron/checksums.json")[name];
  if (basename(archive) !== name || createHash("sha256").update(readFileSync(archive)).digest("hex") !== expected) {
    throw new Error("Electron checksum mismatch");
  }
  config.electronDist = archive;
}
process.env.CSC_IDENTITY_AUTO_DISCOVERY = "false";
const targets = windows ? Platform.WINDOWS.createTarget("dir", Arch.x64)
  : mac ? Platform.MAC.createTarget("dmg", Arch.arm64) : Platform.LINUX.createTarget(["deb", "AppImage"], Arch.x64);
await build({ config, targets, publish: "never" });
if (windows) {
  const payload = join(output, "win-unpacked");
  // The uninstaller knows the exact payload. It must leave user additions alone.
  const owned = join(output,"installed-files.nsh");
  const lines = [];
  function record(folder, prefix="") {
    for (const e of readdirSync(folder,{withFileTypes:true})) {
      const rel=prefix+e.name;
      if (/["\r\n]/.test(rel) || rel.length>700 || e.isSymbolicLink()) throw new Error("Invalid package entry");
      const path='"$INSTDIR\\'+rel.replaceAll("$","$$$$")+'"';
      if (e.isDirectory()) {
        record(join(folder,e.name),rel+"\\");
        lines.push("RMDir "+path);
      } else if (e.isFile()) {
        lines.push("Delete "+path, "IfFileExists "+path+" 0 +2", "StrCpy $RemovalFailed 1");
      }
      else throw new Error("Unsupported Windows file type");
    }
  }
  record(payload);
  writeFileSync(owned,"\ufeff"+lines.join("\r\n")+"\r\n",{flag:"wx"});
  if (stable) signExecutable(join(payload,"Misaka.exe"));
  const compiler = env.MISAKA_NSIS_COMPILER ?? "makensis";
  if (compiler !== "makensis" && (!isAbsolute(compiler) || basename(compiler).toLowerCase() !== "makensis.exe")) {
    throw new Error("Invalid NSIS compiler path");
  }
  execFileSync(compiler, [
    "/V2", "/INPUTCHARSET", "UTF8",
    ...(env.MISAKA_COMPRESSION === "lzma" ? ["/DRELEASE_COMPRESSION"] : []),
    "/DAPP_VERSION=" + version, "/DSLOT=" + slot, "/DOWNED_FILES=" + owned,
    ...(stable ? ["/DRELEASE_CERT=" + env.MISAKA_WINDOWS_CERT_SHA1, "/DSIGNTOOL=" + env.MISAKA_SIGNTOOL] : []),
    "/DPAYLOAD=" + payload, "/DOUTPUT=" + target, "build/installer.nsi"
  ], { stdio: "inherit" });
  if (stable) signExecutable(target);
}
if (stable && mac) await notarize(join(output, "Misaka-Desktop-"+version+"-macos-arm64.dmg"));
writeFileSync(join(output, "bundle.json"), encoded, { flag: "wx" });
console.log(`Desktop build (${layout.signature}): ${output}`);
