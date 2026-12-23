// Run only after the selected native jobs have finished. Hash the actual files.
import { execFileSync } from "node:child_process";
import { createHash, createPrivateKey, createPublicKey, sign } from "node:crypto";
import { createReadStream, fstatSync, lstatSync, readFileSync, readdirSync, writeFileSync } from "node:fs";
import { isAbsolute, join } from "node:path";
import { pathToFileURL } from "node:url";
import { repository, signedUpdate, verifiedFeed, releaseTargets, compare } from "../dist/update-source.js";

const load = (file) => JSON.parse(readFileSync(file, "utf8"));
const commit = (v) => typeof v === "string" && /^(?!0{40})[a-f0-9]{40}$/.test(v);
function readManifest(root, target) {
  const path = join(root, target.manifest);
  if (!lstatSync(path).isFile()) throw new Error("Expected a regular manifest file");
  const data = readFileSync(path);
  return { sidecar: JSON.parse(data.toString("utf8")), sha256: createHash("sha256").update(data).digest("hex") };
}

async function validateSidecar(root, channel, identity, target, record) {
  const { sidecar, sha256 } = record;
  const expected = channel === "stable" ? target.signature :
    target.platform === "darwin" ? "adhoc-internal" : "unsigned-internal";
  if (
    sidecar.appVersion !== identity.version ||
    sidecar.guiVersion !== identity.version ||
    sidecar.arch !== target.arch ||
    sidecar.platform !== target.platform ||
    sidecar.apiMajor !== 1 ||
    sidecar.agentCommit !== identity.agentCommit ||
    sidecar.guiCommit !== identity.guiCommit ||
    sidecar.agentVersion !== identity.agentVersion ||
    sidecar.signature !== expected ||
    !commit(sidecar.agentCommit) ||
    !commit(sidecar.guiCommit) ||
    Object.hasOwn(sidecar, "portable") !== (target.platform === "linux")
  )
    throw new Error("Source pair or signature mismatch");
  if (identity.manifests && identity.manifests[target.manifest].sha256 !== sha256)
    throw new Error("Manifest digest mismatch");
  const assets = [];
  for (const [index, format] of target.formats.entries()) {
    const asset = index ? sidecar.portable : sidecar.installer;
    const name = "Misaka-Desktop-" + identity.version + "-" + format;
    if (asset?.name !== name || Object.keys(asset).length !== 3) throw new Error("Wrong artifact");
    const path = join(root, name);
    const meta = lstatSync(path);
    if (!meta.isFile() || !meta.size || meta.size !== asset.bytes) throw new Error("Size mismatch");
    const hash = createHash("sha256");
    for await (const chunk of createReadStream(path)) hash.update(chunk);
    if (hash.digest("hex") !== asset.sha256) throw new Error("Digest mismatch");
    assets.push({ name, bytes: meta.size, sha256: asset.sha256 });
  }
  return assets;
}

function requireSelectedArtifacts(root, targets, assets) {
  const selected = new Set([...targets.map(t => t.manifest), ...assets.map(a => a.name)]);
  for (const name of readdirSync(root)) {
    if (/^(?:desktop-manifest.*\.json|Misaka-Desktop-.*\.(?:exe|dmg|deb|AppImage))$/i.test(name) && !selected.has(name))
      throw new Error("Unexpected desktop artifact for this release profile");
  }
}

function readSigningKey() {
  const file = process.env.MISAKA_RELEASE_KEY_FILE;
  if (file !== "-") return createPrivateKey(readFileSync(file));
  if (process.stdin.isTTY || fstatSync(0).isFile()) throw new Error("Provide a PKCS8 DER key over a local pipe");
  const der = readFileSync(0);
  try {
    return createPrivateKey({ key: der, format: "der", type: "pkcs8" });
  } finally {
    der.fill(0);
  }
}

// The signing host must check the actual Windows setup, independently of its JSON.
function verifyWindowsSetup(root, asset) {
  const { SystemRoot, MISAKA_WINDOWS_CERT_SHA1: thumbprint } = process.env;
  if (process.platform !== "win32" || process.arch !== "x64" || !SystemRoot || !isAbsolute(SystemRoot) ||
      !/^[a-f0-9]{40}$/i.test(thumbprint ?? ""))
    throw new Error("Windows signing requires a Windows x64 host and an approved certificate thumbprint");
  const script = [
    "$ErrorActionPreference='Stop'",
    "$s = Get-AuthenticodeSignature -LiteralPath $env:MISAKA_SETUP",
    "if ($s.Status -ne 'Valid' -or !$s.TimeStamperCertificate -or $s.SignerCertificate.Thumbprint -ne $env:MISAKA_WINDOWS_CERT_SHA1) { exit 1 }",
    "if ((Get-FileHash -Algorithm SHA256 -LiteralPath $env:MISAKA_SETUP).Hash -ne $env:MISAKA_SHA256) { exit 1 }"
  ].join("; ");
  execFileSync(join(SystemRoot, "System32/WindowsPowerShell/v1.0/powershell.exe"),
    ["-NoProfile", "-NonInteractive", "-Command", script], {
      env: { SystemRoot, WINDIR: SystemRoot, MISAKA_WINDOWS_CERT_SHA1: thumbprint,
        MISAKA_SETUP: join(root, asset.name), MISAKA_SHA256: asset.sha256 },
      windowsHide: true, timeout: 60000, stdio: "ignore"
    });
}

export async function attest(root, channel, publicKey, key, profile = "all") {
  if (
    key.asymmetricKeyType !== "ed25519" ||
    createPublicKey(key).export({ format: "der", type: "spki" }).toString("base64") !== publicKey
  )
    throw new Error("The signing identity must match the embedded update key.");
  const targets = releaseTargets(profile, channel);
  const records = targets.map(target => readManifest(root, target));
  const first = records[0].sidecar;
  const identity = {
    version: first.appVersion,
    guiCommit: first.guiCommit,
    agentCommit: first.agentCommit,
    agentVersion: first.agentVersion
  };
  compare(identity.version, identity.version);
  const assets = [];
  const manifests = {};
  for (const [index, target] of targets.entries()) {
    const record = records[index];
    assets.push(...await validateSidecar(root, channel, identity, target, record));
    manifests[target.manifest] = { signature: record.sidecar.signature, sha256: record.sha256 };
  }
  requireSelectedArtifacts(root, targets, assets);
  if (profile === "windows-linux") verifyWindowsSetup(root, assets.find(a => a.name.endsWith("Setup.exe")));
  const selection = profile === "all" ? { schema: 1 } : { schema: 2, profile, manifests };
  const data = Buffer.from(JSON.stringify({ ...selection, repository, channel, apiMajor: 1, ...identity, assets }));
  const envelope = { message: data.toString("base64"), signature: sign(null, data, key).toString("base64") };
  for (const { platform, arch } of targets)
    for (const portable of platform === "linux" ? [true, false] : [false])
      signedUpdate(envelope, { channel, platform, arch, publicKey, portable, version: "0.0.0" }, identity.version);
  return envelope;
}

export async function checkRelease(root, envelope, opts, expectedProfile) {
  const { feed, profile, platform } = verifiedFeed(envelope, opts);
  if (expectedProfile !== undefined && profile !== expectedProfile) throw new Error("Unexpected release profile");
  requireSelectedArtifacts(root, releaseTargets(profile, opts.channel), feed.assets);
  const assets = await validateSidecar(root, opts.channel, feed, platform, readManifest(root, platform));
  for (const [index, asset] of assets.entries()) {
    const signed = signedUpdate(envelope, { ...opts, portable: index === 1 }, feed.version);
    if (signed.asset.sha256 !== asset.sha256 || signed.asset.bytes !== asset.bytes)
      throw new Error("Unattested payload");
  }
}

if (process.argv[1] && import.meta.url === pathToFileURL(process.argv[1]).href) {
  const [, , action, root, channel = "stable", profile, ...extra] = process.argv;
  if (!root || extra.length) throw new Error("Expected sign|check ROOT [stable|pilot] [all|windows-linux|linux]");
  const publicKey = process.env.MISAKA_UPDATE_PUBLIC_KEY;
  const file = join(root, "desktop-update.json");
  if (action === "sign") {
    const envelope = await attest(root, channel, publicKey, readSigningKey(), profile);
    if (channel === "stable" && (profile === undefined || profile === "all")) {
      const { feed } = verifiedFeed(envelope, { publicKey, channel, platform: "win32", arch: "x64", version: "0.0.0" });
      verifyWindowsSetup(root, feed.assets.find(a => a.name.endsWith("Setup.exe")));
    }
    writeFileSync(file, JSON.stringify(envelope) + "\n", { flag: "wx" });
  } else if (action === "check") {
    const opts = { platform: process.platform, arch: process.arch, publicKey, channel, version: "0.0.0" };
    await checkRelease(root, load(file), opts, profile);
  } else throw new Error("Specify sign or check");
}
