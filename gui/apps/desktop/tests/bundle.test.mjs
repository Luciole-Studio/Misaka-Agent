import assert from "node:assert/strict";
import fs from "node:fs";
import { chmodSync, mkdtempSync, mkdirSync, rmSync, symlinkSync, writeFileSync } from "node:fs";
import { dirname, join } from "node:path";
import { tmpdir } from "node:os";
import { test } from "node:test";
import { createManifest, verifyBundle } from "../dist/bundle.js";

function binary(platform) {
  const header = Buffer.alloc(128);
  if (platform === "win32") {
    header.write("MZ"); header.writeUInt32LE(64, 60); header.write("PE\0\0", 64); header.writeUInt16LE(0x8664, 68);
  } else if (platform === "linux") {
    header.write("\x7fELF\x02\x01\x01"); header.writeUInt16LE(3, 16); header.writeUInt16LE(62, 18);
  } else {
    header.writeUInt32LE(0xfeedfacf); header.writeUInt32LE(0x0100000c, 4); header.writeUInt32LE(2, 12);
  }
  return header;
}

function packageFixture(t, platform = "win32", arch = "x64") {
  const resources = mkdtempSync(join(tmpdir(), "内测 资料 "));
  t.after(() => rmSync(resources, { recursive: true, force: true }));
  const agent = join(resources, "agent"), web = join(resources, "web");
  mkdirSync(web);
  const python = platform === "win32" ? "python/python.exe" : "python/bin/python3";
  for (const path of [python, ...["uv", "rg", "fd", "git", "pdftotext"].map(
    tool => "tools/" + tool + (platform === "win32" ? ".exe" : "")
  )]) {
    const file = join(agent, path);
    mkdirSync(dirname(file), { recursive: true });
    writeFileSync(file, binary(platform), { mode: 0o755 });
  }
  writeFileSync(join(web, "index.html"), "offline");
  const source = { agent, web, guiVersion: "0.1.0", agentVersion: "0.19.31",
    guiCommit: "a".repeat(40), agentCommit: "b".repeat(40), platform, arch };
  const manifest = createManifest(source);
  return { resources, manifest, platform, arch, guiVersion: "0.1.0", source };
}

for (const [platform, arch] of [["linux", "x64"], ["darwin", "arm64"], ["win32", "x64"]]) {
  test(platform + " native binaries, paths and architecture must match before launch", t => {
    const inputs = packageFixture(t, platform, arch);
    const bundle = verifyBundle(inputs);
    assert.equal(bundle.platform, platform);
    const python = platform === "win32" ? "python/python.exe" : "python/bin/python3";
    assert.equal(bundle.program, join(inputs.resources, "agent", python));
    assert.equal(inputs.manifest.python, python);
    assert.equal(inputs.manifest.tools, "tools");
    for (const change of [{ python: "../python" }, { extra: true }, { tools: "python" }, { guiCommit: "0".repeat(40) }]) {
      assert.throws(() => verifyBundle({ ...inputs, manifest: { ...inputs.manifest, ...change } }));
    }
    const tool = join(inputs.source.agent, "tools", platform === "win32" ? "git.exe" : "git");
    if (platform !== "win32" && process.platform !== "win32") {
      chmodSync(tool, 0o644);
      assert.throws(() => verifyBundle(inputs));
      chmodSync(tool, 0o755);
    }
    writeFileSync(tool, binary(platform === "win32" ? "linux" : "win32"));
    assert.throws(() => verifyBundle({ ...inputs, manifest: createManifest(inputs.source) }));
    rmSync(tool);
    assert.throws(() => verifyBundle({ ...inputs, manifest: createManifest(inputs.source) }));
  });
}

test("packaging rejects user profiles, keys, untracked settings and unsupported architectures", t => {
  const { source } = packageFixture(t);
  for (const name of ["auth.json", ".env.local", "MisakaHome", ".npmrc", "workspaces.db"]) {
    const path = join(source.agent, name);
    writeFileSync(path, "never package");
    assert.throws(() => createManifest(source));
    rmSync(path);
  }
  assert.throws(() => createManifest({ ...source, platform: "linux", arch: "arm64" }));
});

test("fixed executable path and Python safe mode, even with Chinese names and spaces", t => {
  const inputs = packageFixture(t);
  const bundle = verifyBundle(inputs);
  assert.equal(bundle.program, join(inputs.resources, "agent", "python", "python.exe"));
  assert.deepEqual(bundle.prefix, ["-s", "-P", "-B", "-m", "misaka"]);
  assert.equal(bundle.uiDir, join(inputs.resources, "web"));
  assert.equal(bundle.agentVersion, "0.19.31");
});

test("wrong ABI, source, version or signing status never accepted", t => {
  const inputs = packageFixture(t);
  for (const patch of [
    { platform: "darwin" }, { arch: "arm64" }, { guiVersion: "0.2.0" },
    { guiCommit: "main" }, { agentCommit: "../bad" }, { apiMajor: 2 },
    { signature: "signed" }, { agentVersion: "unknown" }, { schema: 99 }
  ]) {
    assert.throws(() => verifyBundle({ ...inputs, manifest: { ...inputs.manifest, ...patch } }));
  }
  assert.throws(() => verifyBundle({ ...inputs, arch: "arm64" }));
});

test("bad digest, extra Python module or changed UI fail closed", t => {
  for (const path of ["agent/python/python.exe", "agent/python/evil.py", "web/index.html"]) {
    const inputs = packageFixture(t);
    writeFileSync(join(inputs.resources, path), "changed");
    assert.throws(() => verifyBundle(inputs));
  }
});

test("junctions and symbolic links cannot redirect payloads", t => {
  const inputs = packageFixture(t);
  try {
    symlinkSync(join(inputs.resources, "web"), join(inputs.resources, "agent", "extra"), "junction");
  } catch (error) {
    if (error.code !== "EPERM" || process.platform !== "win32" || process.env.CI) throw error;
    return t.skip("Host denies creation of an NTFS junction. Native Windows CI must run this case.");
  }
  assert.throws(() => verifyBundle(inputs));
});

test("a non-regular directory entry is rejected before its target is read", t => {
  const inputs = packageFixture(t);
  const read = fs.readdirSync;
  t.mock.method(fs, "readdirSync", (dir, options) => {
    const rows = read(dir, options);
    if (dir === inputs.source.agent) rows.push({
      name: "redirect", isDirectory: () => false, isFile: () => false, isSymbolicLink: () => true
    });
    return rows;
  });
  assert.throws(() => verifyBundle(inputs), /link/);
});
