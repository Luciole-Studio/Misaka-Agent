import assert from "node:assert/strict";
import { test } from "node:test";
import { createHash, generateKeyPairSync, sign } from "node:crypto";
import { spawnSync } from "node:child_process";
import { mkdtempSync, writeFileSync, readFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { authorizationUrl, skin } from "../dist/appearance.js";
import { DesktopUpdater, latest, signedUpdate } from "../dist/update-source.js";
import { attest } from "../build/attest.mjs";

const fixtures = () => mkdtempSync(join(tmpdir(), "misaka-delivery-"));
const keys = generateKeyPairSync("ed25519");
const publicKey = keys.publicKey.export({ format: "der", type: "spki" }).toString("base64");
const options = { platform: "win32", arch: "x64", channel: "stable", version: "0.6.0", publicKey };
const release = { tag_name: "desktop-v0.10.0", draft: false, prerelease: false };
const rows = [
  release,
  { ...release, tag_name: "v99.0.0" },
  { ...release, tag_name: "desktop-pilot-v0.11.0", prerelease: true },
  { ...release, tag_name: "desktop-v0.12.0", draft: true }
];

test("authorization and imported backgrounds are strictly scoped", () => {
  const dir = fixtures();
  for (const url of [
    "https://chatgpt.com/settings/usage",
    "https://github.com/login/device",
    "https://auth.openai.com/api/accounts/authorize?state=1",
    "https://auth.openai.com/oauth/authorize",
    "https://mcp.notion.com/authorize",
    "https://www.notion.so/install-integration",
    "https://api.notion.com/v1/oauth/authorize"
  ])
    assert.equal(authorizationUrl(url), url);
  for (const url of [
    "https://chatgpt.com/settings/usage?next=extra",
    "http://github.com/login/device",
    "https://example.org/",
    "https://github.com/owner/repo",
    "https://github.com:8443/login/device",
    "https://x@github.com/login/device",
    "https://mcp.notion.com/foo"
  ])
    assert.throws(() => authorizationUrl(url));
  const data =
    "data:image/png;base64," +
    readFileSync(new URL("../build/brand-icon.png", import.meta.url)).toString("base64");
  assert.equal(skin(dir), "");
  assert.equal(skin(dir, data), data);
  assert.equal(skin(dir), data);
  for (const bad of ["file:///x", "data:image/svg+xml,txt", "data:image/jpeg;base64,QWE=", data + "!"])
    assert.throws(() => skin(dir, bad));
  skin(dir, "");
  assert.equal(skin(dir), "");
});

async function fixture(profile = "all", signed = true) {
  const root = fixtures();
  const entry = (name) => {
    const data = Buffer.from("demo/" + name);
    writeFileSync(join(root, name), data);
    return { name, sha256: createHash("sha256").update(data).digest("hex"), bytes: data.length };
  };
  for (const [platform, arch, suffix, signature, manifest] of [
    ["win32", "x64", "windows-x64-Setup.exe", "authenticode", "desktop-manifest.json"],
    ["darwin", "arm64", "macos-arm64.dmg", "developer-id-notarized", "desktop-manifest-macos-arm64.json"],
    ["linux", "x64", "linux-x64.deb", "ed25519-manifest", "desktop-manifest-linux-x64.json"]
  ]) {
    if (profile !== "all" && (platform === "darwin" || (platform === "win32" && profile === "linux")))
      continue;
    const prefix = "Misaka-Desktop-0.10.0-";
    writeFileSync(
      join(root, manifest),
      JSON.stringify({
        platform,
        arch,
        appVersion: "0.10.0",
        guiVersion: "0.10.0",
        apiMajor: 1,
        signature,
        agentVersion: "0.19.31",
        agentCommit: "a".repeat(40),
        guiCommit: "b".repeat(40),
        installer: entry(prefix + suffix),
        ...(platform === "linux" ? { portable: entry(prefix + "linux-x64.AppImage") } : {})
      })
    );
  }
  if (!signed) return { root };
  // A synthetic feed exercises the client without bypassing Windows certificate checks in the signer.
  if (profile === "windows-linux") {
    const manifests = {};
    const assets = [];
    for (const name of ["desktop-manifest.json", "desktop-manifest-linux-x64.json"]) {
      const bytes = readFileSync(join(root, name));
      const record = JSON.parse(bytes);
      manifests[name] = { signature: record.signature, sha256: createHash("sha256").update(bytes).digest("hex") };
      assets.push(record.installer);
      if (record.portable) assets.push(record.portable);
    }
    return { root, envelope: signedFixture({
      schema: 2, channel: "stable", repository: "Luciole-Studio/Misaka-Agent", apiMajor: 1,
      profile, manifests, assets, version: "0.10.0", agentVersion: "0.19.31",
      agentCommit: "a".repeat(40), guiCommit: "b".repeat(40)
    }) };
  }
  return { root, envelope: await attest(root, "stable", publicKey, keys.privateKey, profile) };
}

test("production updates bind both commits, channel, platform, filename, payload and version", async () => {
  assert.equal(latest(rows, options), "0.10.0");
  assert.equal(latest(rows, { ...options, channel: "pilot" }), "0.11.0");
  const { root, envelope } = await fixture();
  for (const invalid of [
    { publicKey: "" },
    { platform: "unsupported" },
    { version: "1.0.0" },
    { channel: "pilot" }
  ])
    assert.throws(() => signedUpdate(envelope, { ...options, ...invalid }, "0.10.0"));
  assert.throws(() => signedUpdate({ ...envelope, message: "YWJj" }, options, "0.10.0"));
  const linux = signedUpdate(envelope, { ...options, portable: true, platform: "linux" }, "0.10.0");
  assert.match(linux.asset.name, /\.AppImage$/);
  const mac = signedUpdate(envelope, { ...options, platform: "darwin", arch: "arm64" }, "0.10.0");
  assert.match(mac.asset.name, /\.dmg$/);
  writeFileSync(join(root, mac.asset.name), "changed");
  await assert.rejects(attest(root, "stable", publicKey, keys.privateKey));
});

test("daily/manual policy, network gating, verified file and final recheck", async () => {
  const { root, envelope } = await fixture();
  const urls = [];
  const io = async (url) => {
    urls.push(url);
    return url.endsWith(".json") ? envelope : rows;
  };
  const bytes = async (url) => new Response(readFileSync(join(root, url.split("/").at(-1)))).body;
  const dir = fixtures();
  const center = new DesktopUpdater(dir, options, () => {}, io, bytes);
  await center.check();
  assert.equal(urls.length, 0);
  center.setNetwork(true);
  center.setMode("manual");
  await center.due();
  assert.equal(urls.length, 0);
  center.setMode("daily");
  await center.due();
  await center.due();
  assert.deepEqual(urls, [
    "https://api.github.com/repos/Luciole-Studio/Misaka-Agent/releases?per_page=30",
    "https://github.com/Luciole-Studio/Misaka-Agent/releases/download/desktop-v0.10.0/desktop-update.json"
  ]);
  assert.equal(center.status().phase, "available");
  assert.equal(new DesktopUpdater(dir, options, () => {}).status().checked, center.status().checked);
  await center.download();
  const file = await center.installer();
  assert.ok(file);
  assert.equal(await center.installer(true), undefined);
  center.setMode("exit");
  assert.equal(await center.installer(true), file);
  center.setNetwork(false);
  assert.equal(await center.installer(), undefined);
  center.setNetwork(true);
  writeFileSync(file, "corrupt");
  await assert.rejects(center.installer());
  assert.equal(center.status().phase, "failed");
});

test("automatic download rejects partial files and never executes an untrusted release", async () => {
  const { envelope } = await fixture();
  const io = async (url) => (url.endsWith(".json") ? envelope : rows);
  const rejected = new DesktopUpdater(
    fixtures(),
    options,
    () => {},
    io,
    async () => new Response("broken").body
  );
  rejected.setNetwork(true);
  rejected.setMode("exit");
  await rejected.due();
  assert.equal(rejected.status().phase, "failed");
  assert.equal(await rejected.installer(true), undefined);
  const manual = new DesktopUpdater(fixtures(), { ...options, publicKey: "" }, () => {}, io);
  manual.setNetwork(true);
  await manual.check();
  assert.equal(manual.status().phase, "unverified");
  assert.throws(() => manual.setMode("exit"));
  assert.equal(await manual.installer(), undefined);
});

import { diagnosticText } from "../dist/diagnostics.js";
test("startup and export diagnostics translate without mixing in private details", () => {
  for (const [lang, expected] of [
    ["zh-CN", "启动"],
    ["en", "start"],
    ["ja", "起動"]
  ])
    assert.ok(JSON.parse(diagnosticText("boot", "0.6.0", lang)).guidance.includes(expected));
});

test("a native signature failure cannot trap the application in an update-on-quit loop", async () => {
  const {root,envelope} = await fixture()
  const io = async url => url.endsWith(".json") ? envelope : rows
  const bytes = async url => new Response(readFileSync(join(root,url.split("/").at(-1)))).body
  const home = fixtures()
  const updater = new DesktopUpdater(home,options,()=>{},io,bytes)
  updater.setNetwork(true)
  updater.setMode("exit")
  await updater.due()
  assert.equal(updater.status().phase,"ready")
  await assert.rejects(updater.installer(true,async()=>{throw new Error("rejected")}),/rejected/)
  assert.equal(updater.status().phase,"failed")
  assert.equal(updater.status().mode,"daily")
  assert.equal(await updater.installer(true),undefined)
  assert.equal(new DesktopUpdater(home,options,()=>{}).status().mode,"daily")
})

test("the installed application must contain the same release key as the signed feed", async () => {
  const {verifyEmbeddedRelease} = await import("../build/signatures.mjs")
  const {createPackage} = await import("@electron/asar")
  const folder=fixtures(), output=fixtures()
  const path=join(output,"app.asar")
  const version="0.6.0"
  writeFileSync(join(folder,"package.json"),JSON.stringify({version,misakaGuiVersion:version,
    misakaRelease:{channel:"stable", publicKey}}))
  await createPackage(folder,path)
  verifyEmbeddedRelease(path,version,publicKey)
  const alternate=generateKeyPairSync("ed25519").publicKey.export({type:"spki",format:"der"}).toString("base64")
  assert.throws(()=>verifyEmbeddedRelease(path,version,alternate))
  assert.throws(()=>verifyEmbeddedRelease(path,"0.5.0",publicKey))
  assert.throws(()=>verifyEmbeddedRelease(path,version,""))
})


const linuxOptions = { ...options, platform: "linux" };
const macOptions = { ...options, platform: "darwin", arch: "arm64" };
const decode = envelope => JSON.parse(Buffer.from(envelope.message, "base64").toString("utf8"));
function signedFixture(body) {
  const bytes = Buffer.from(JSON.stringify(body));
  return { message: bytes.toString("base64"), signature: sign(null, bytes, keys.privateKey).toString("base64") };
}

for (const profile of ["windows-linux", "linux"]) {
  test(profile + " binds exactly its native assets and rejects excluded clients", async () => {
    const { root, envelope } = await fixture(profile);
    const feed = decode(envelope);
    assert.equal(feed.profile, profile);
    assert.equal(feed.assets.length, profile === "linux" ? 2 : 3);
    assert.match(signedUpdate(envelope, linuxOptions, feed.version).asset.name, /\.deb$/);
    assert.match(signedUpdate(envelope, { ...linuxOptions, portable: true }, feed.version).asset.name, /\.AppImage$/);
    assert.throws(() => signedUpdate(envelope, macOptions, feed.version), /platform/);
    if (profile === "linux") {
      assert.throws(() => signedUpdate(envelope, options, feed.version), /platform/);
    } else {
      assert.match(signedUpdate(envelope, options, feed.version).asset.name, /Setup\.exe$/);
    }
    const { checkRelease } = await import("../build/attest.mjs");
    await checkRelease(root, envelope, linuxOptions, profile);
    await assert.rejects(checkRelease(root, envelope, macOptions), /platform/);
    await assert.rejects(checkRelease(root, envelope, linuxOptions, "all"));
    const sidecar = join(root, "desktop-manifest-linux-x64.json");
    writeFileSync(sidecar, readFileSync(sidecar, "utf8") + " ");
    await assert.rejects(checkRelease(root, envelope, linuxOptions), /manifest/i);
    const updater = new DesktopUpdater(fixtures(), macOptions, () => assert.fail("unavailable update"),
      async url => url.endsWith(".json") ? envelope : rows, async () => assert.fail("download"));
    updater.setNetwork(true);
    await updater.due();
    assert.equal(updater.status().phase, "failed");
    assert.equal(updater.status().available, "");
    assert.equal(await updater.installer(), undefined);
  });
}

test("partial updates reject mixed targets, hidden downgrades and incomplete companion assets", async () => {
  const { envelope } = await fixture("windows-linux");
  const feed = decode(envelope);
  for (const mutate of [
    x => { x.profile = "linux"; },
    x => { x.profile = "windows"; },
    x => { x.schema = 1; },
    x => { x.assets.pop(); },
    x => { x.assets[1] = x.assets[0]; },
    x => { x.assets.at(-1).sha256 = "invalid"; },
    x => { x.assets[1].signature = "unsigned-internal"; },
    x => { x.manifests["desktop-manifest.json"].signature = "unsigned-internal"; },
    x => { delete x.manifests["desktop-manifest.json"]; },
    x => { x.channel = "pilot"; },
    x => { x.agentVersion = ""; }
  ]) {
    const candidate = structuredClone(feed);
    mutate(candidate);
    assert.throws(() => signedUpdate(signedFixture(candidate), options, feed.version));
  }
  const legacy = decode((await fixture()).envelope);
  assert.equal(legacy.schema, 1);
  legacy.assets.pop();
  assert.throws(() => signedUpdate(signedFixture(legacy), options, legacy.version));
  assert.throws(() => signedUpdate(envelope, { ...options, version: feed.version }, feed.version));
  const { root } = await fixture("linux", false);
  for (const choice of ["all", "windows", "mac", "", "windows-linux"]) {
    await assert.rejects(attest(root, "stable", publicKey, keys.privateKey, choice));
  }
  await assert.rejects(attest(root, "pilot", publicKey, keys.privateKey, "linux"));
  writeFileSync(join(root, "Misaka-Desktop-0.10.0-windows-x64-Setup.exe"), "extra");
  await assert.rejects(attest(root, "stable", publicKey, keys.privateKey, "linux"), /unexpected/i);
});

test("the signing CLI reads an ephemeral PKCS8 DER key over stdin and refuses a mismatched identity", async () => {
  const { root } = await fixture("linux", false);
  const der = keys.privateKey.export({ type: "pkcs8", format: "der" });
  function run(input, extra = []) {
    return spawnSync(process.execPath, ["build/attest.mjs", "sign", root, "stable", "linux", ...extra], {
      input, encoding: "utf8", env: { SystemRoot: process.env.SystemRoot, TEMP: tmpdir(), TMP: tmpdir(),
        MISAKA_UPDATE_PUBLIC_KEY: publicKey, MISAKA_RELEASE_KEY_FILE: "-" }
    });
  }
  try {
    assert.notEqual(run(Buffer.from("malformed")).status, 0);
    assert.notEqual(run(generateKeyPairSync("ed25519").privateKey.export({ type: "pkcs8", format: "der" })).status, 0);
    assert.notEqual(run(der, ["extra"]).status, 0);
    const result = run(der);
    assert.equal(result.status, 0, result.stderr);
    const envelope = JSON.parse(readFileSync(join(root, "desktop-update.json"), "utf8"));
    assert.match(signedUpdate(envelope, linuxOptions, "0.10.0").asset.name, /\.deb$/);
    assert.notEqual(run(der).status, 0);
  } finally {
    der.fill(0);
  }
});


test("the two-platform signer rejects an unsigned Setup even with a matching sidecar", async () => {
  const { root } = await fixture("windows-linux", false);
  const der = keys.privateKey.export({ type: "pkcs8", format: "der" });
  try {
    const result = spawnSync(process.execPath, ["build/attest.mjs", "sign", root, "stable", "windows-linux"], {
      input: der, encoding: "utf8", env: { SystemRoot: process.env.SystemRoot, TEMP: tmpdir(), TMP: tmpdir(),
        MISAKA_UPDATE_PUBLIC_KEY: publicKey, MISAKA_RELEASE_KEY_FILE: "-", MISAKA_WINDOWS_CERT_SHA1: "1".repeat(40) }
    });
    assert.notEqual(result.status, 0);
    assert.match(result.stderr, /verifyWindowsSetup/);
    assert.throws(() => readFileSync(join(root, "desktop-update.json")), { code: "ENOENT" });
  } finally {
    der.fill(0);
  }
});
