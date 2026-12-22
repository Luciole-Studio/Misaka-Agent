// Run only after the three native jobs have finished. The signing job accepts
// real files, not uploaded checksums as a substitute for those files.
import { createHash, createPrivateKey, createPublicKey, sign } from "node:crypto";
import { createReadStream, lstatSync, readFileSync, writeFileSync } from "node:fs";
import { join } from "node:path";
import { pathToFileURL } from "node:url";
import { repository, signedUpdate, compare } from "../dist/update-source.js";

const targets = [
  ["win32", "x64", "desktop-manifest.json", "authenticode"],
  ["linux", "x64", "desktop-manifest-linux-x64.json", "ed25519-manifest"],
  ["darwin", "arm64", "desktop-manifest-macos-arm64.json", "developer-id-notarized"]
];
const load = (file) => JSON.parse(readFileSync(file, "utf8"));
const commit = (v) => typeof v === "string" && /^(?!0{40})[a-f0-9]{40}$/.test(v);
export async function validateSidecar(root, opts, identity, file, signature) {
  const sidecar = load(join(root, file));
  const expected =
    opts.channel === "stable"
      ? signature
      : opts.platform === "darwin"
        ? "adhoc-internal"
        : "unsigned-internal";
  if (
    sidecar.appVersion !== identity.version ||
    sidecar.guiVersion !== identity.version ||
    sidecar.arch !== opts.arch ||
    sidecar.platform !== opts.platform ||
    sidecar.apiMajor !== 1 ||
    sidecar.agentCommit !== identity.agentCommit ||
    sidecar.guiCommit !== identity.guiCommit ||
    sidecar.agentVersion !== identity.agentVersion ||
    sidecar.signature !== expected ||
    !commit(sidecar.agentCommit) ||
    !commit(sidecar.guiCommit)
  )
    throw new Error("Source pair or signature mismatch");
  const suffix =
    opts.platform === "win32"
      ? ["windows-x64-Setup.exe"]
      : opts.platform === "darwin"
        ? ["macos-arm64.dmg"]
        : ["linux-x64.deb", "linux-x64.AppImage"];
  const assets = [];
  for (const [index, format] of suffix.entries()) {
    const asset = index ? sidecar.portable : sidecar.installer;
    const name = "Misaka-Desktop-" + identity.version + "-" + format;
    if (asset.name !== name) throw new Error("Wrong artifact");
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

export async function attest(root, channel, publicKey, key) {
  if (
    !["stable", "pilot"].includes(channel) ||
    key.asymmetricKeyType !== "ed25519" ||
    createPublicKey(key).export({ format: "der", type: "spki" }).toString("base64") !== publicKey
  )
    throw new Error("The signing identity must match the embedded update key.");
  const first = load(join(root, targets[0][2]));
  const identity = {
    version: first.appVersion,
    guiCommit: first.guiCommit,
    agentCommit: first.agentCommit,
    agentVersion: first.agentVersion
  };
  compare(identity.version, identity.version);
  const assets = [];
  for (const [platform, arch, file, signature] of targets)
    assets.push(...(await validateSidecar(root, { channel, platform, arch }, identity, file, signature)));
  const data = Buffer.from(
    JSON.stringify({ schema: 1, repository, channel, apiMajor: 1, ...identity, assets })
  );
  const envelope = { message: data.toString("base64"), signature: sign(null, data, key).toString("base64") };
  for (const [platform, arch] of targets)
    for (const portable of platform === "linux" ? [true, false] : [false])
      signedUpdate(
        envelope,
        { channel, platform, arch, publicKey, portable, version: "0.0.0" },
        identity.version
      );
  return envelope;
}

if (process.argv[1] && import.meta.url === pathToFileURL(process.argv[1]).href) {
  const [, , action, root, channel = "stable"] = process.argv;
  const publicKey = process.env.MISAKA_UPDATE_PUBLIC_KEY;
  const file = join(root, "desktop-update.json");
  if (action === "sign") {
    const privateKey = createPrivateKey(readFileSync(process.env.MISAKA_RELEASE_KEY_FILE));
    const envelope = await attest(root, channel, publicKey, privateKey);
    writeFileSync(file, JSON.stringify(envelope) + "\n", { flag: "wx" });
  } else if (action === "check") {
    const envelope = load(file);
    const [platform, arch, manifest, signature] = targets.find(([p]) => p === process.platform);
    const record = load(join(root, manifest));
    const opts = { platform, arch, publicKey, channel, version: "0.0.0" };
    signedUpdate(envelope, opts, record.appVersion);
    const identity = JSON.parse(Buffer.from(envelope.message, "base64").toString("utf8"));
    const assets = await validateSidecar(root, opts, identity, manifest, signature);
    for (const [index, asset] of assets.entries()) {
      const signed = signedUpdate(envelope, { ...opts, portable: index === 1 }, record.appVersion);
      if (signed.asset.sha256 !== asset.sha256 || signed.asset.bytes !== asset.bytes)
        throw new Error("Unattested payload");
    }
  } else throw new Error("Specify sign or check");
}
