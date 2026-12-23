// Signing is only enabled on a designated native release host. Use identities
// from the OS certificate store and Keychain, never secrets from a renderer.
import { execFileSync } from "node:child_process";
import { createPublicKey } from "node:crypto";
import { closeSync, openSync, readSync, readdirSync, readFileSync } from "node:fs";
import { extractFile } from "@electron/asar";
import { isAbsolute, join } from "node:path";
import { pathToFileURL } from "node:url";

const env = process.env;
function run(tool, args) {
  execFileSync(tool, args, { stdio: "inherit", windowsHide: true, timeout: 30 * 60 * 1000 });
}
export function verifyIdentities(stable, platform, publicKey) {
  if (
    publicKey &&
    createPublicKey({ key: Buffer.from(publicKey, "base64"), format: "der", type: "spki" })
      .asymmetricKeyType !== "ed25519"
  )
    throw new Error("Expected an Ed25519 update public key.");
  if (!stable) return;
  if (!publicKey) throw new Error("No update public key.");
  if (
    platform === "win32" &&
    (!/^[0-9a-f]{40}$/i.test(env.MISAKA_WINDOWS_CERT_SHA1 ?? "") || !isAbsolute(env.MISAKA_SIGNTOOL ?? ""))
  )
    throw new Error("Select an installed signing certificate and SDK.");
  if (platform === "darwin" && (!env.MISAKA_APPLE_IDENTITY || !env.MISAKA_NOTARY_PROFILE))
    throw new Error("A Developer ID identity and a notary profile are required.");
}

export function signExecutable(file) {
  run(env.MISAKA_SIGNTOOL, [
    "sign",
    "/fd",
    "SHA256",
    "/sha1",
    env.MISAKA_WINDOWS_CERT_SHA1,
    "/tr",
    "http://timestamp.digicert.com",
    "/td",
    "SHA256",
    file
  ]);
  run(env.MISAKA_SIGNTOOL, ["verify", "/pa", "/all", "/tw", file]);
}

function appleSign(file) {
  run("/usr/bin/codesign", [
    "--force",
    "--timestamp",
    "--options",
    "runtime",
    "--sign",
    env.MISAKA_APPLE_IDENTITY,
    file
  ]);
  run("/usr/bin/codesign", ["--verify", "--strict", file]);
}
export function signRuntime(folder) {
  for (const entry of readdirSync(folder, { withFileTypes: true })) {
    const path = join(folder, entry.name);
    if (entry.isDirectory()) {
      signRuntime(path);
      continue;
    }
    if (!entry.isFile()) throw new Error("Expected materialized runtime files.");
    const fd = openSync(path, "r");
    const header = Buffer.alloc(4);
    try {
      readSync(fd, header, 0, 4, 0);
    } finally {
      closeSync(fd);
    }
    if (["cffaedfe", "cafebabe", "cafebabf"].includes(header.toString("hex"))) appleSign(path);
  }
}
export async function notarize(path) {
  const disk = path.endsWith(".dmg");
  if (disk) appleSign(path);
  const file = disk ? path : join(env.TMPDIR || env.TEMP || "/tmp", "Misaka-" + process.pid + ".zip");
  if (!disk) run("/usr/bin/ditto", ["-c", "-k", "--keepParent", path, file]);
  run("/usr/bin/xcrun", [
    "notarytool",
    "submit",
    file,
    "--keychain-profile",
    env.MISAKA_NOTARY_PROFILE,
    "--wait"
  ]);
  run("/usr/bin/xcrun", ["stapler", "staple", path]);
  run("/usr/bin/xcrun", ["stapler", "validate", path]);
}

export function verifyEmbeddedRelease(archive,version,publicKey) {
  const metadata = JSON.parse(extractFile(archive,"package.json").toString("utf8"));
  const trust = metadata.misakaRelease;
  if (!publicKey || trust?.channel !== "stable" || trust.publicKey !== publicKey
      || metadata.version !== version || metadata.misakaGuiVersion !== version) {
    throw new Error("Packaged update key, channel or desktop version is inconsistent.");
  }
  const key=createPublicKey({key:Buffer.from(publicKey,"base64"),format:"der",type:"spki"});
  if(key.asymmetricKeyType!=="ed25519") throw new Error("Unsupported signing key.");
}

if (process.argv[1] && import.meta.url === pathToFileURL(process.argv[1]).href) {
  const [, , action, output, spec, target] = process.argv;
  const config = JSON.parse(readFileSync(join(spec, "versions.json"), "utf8"));
  const row = config.targets[target];
  if (action !== "check" || row.platform !== process.platform || row.arch !== process.arch)
    throw new Error("native target");
  const platform = row.platform;
  const prefix = "Misaka-Desktop-" + config.desktop_version + "-";
  const app = join(output, row.unpacked);
  verifyEmbeddedRelease(join(app,row.resources,"app.asar"),config.desktop_version,env.MISAKA_UPDATE_PUBLIC_KEY);
  if (platform === "win32") {
    const tool = env.MISAKA_SIGNTOOL || "signtool.exe";
    for (const file of [join(app, row.executable), join(app, row.resources, "agent/bin/misaka.exe"),
      join(output, prefix + "windows-x64-Setup.exe")])
      run(tool, ["verify", "/pa", "/all", "/tw", file]);
  } else if (platform === "darwin") {
    const disk = join(output, prefix + "macos-arm64.dmg");
    for (const item of [app, disk]) run("/usr/bin/xcrun", ["stapler", "validate", item]);
    run("/usr/sbin/spctl", ["--assess", "--type", "execute", app]);
    run("/usr/sbin/spctl", ["--assess", "--type", "open", "--context", "context:primary-signature", disk]);
  } else if (platform !== "linux") throw new Error("unknown target");
}
