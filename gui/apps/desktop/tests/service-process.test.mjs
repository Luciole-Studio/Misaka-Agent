import { test } from "node:test";
import assert from "node:assert/strict";
import { dirname, join } from "node:path";
import { fileURLToPath } from "node:url";
import { mkdirSync, mkdtempSync, rmSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { developmentBundle } from "../dist/bundle.js";
import { childEnvironment, startManagedService, validateOrigin } from "../dist/service-process.js";
import { diagnosticText } from "../dist/diagnostics.js";
const cwd = dirname(fileURLToPath(import.meta.url));
const bundle = mode => ({
  cwd, program: process.execPath, uiDir: join(cwd, "中文 资料"),
  agentVersion: "0.19.31", prefix: [join(cwd, "fake-service.mjs"), mode]
});

test("service and probe opt out before any shell starts", () => {
  const parent = { POWERSHELL_TELEMETRY_OPTOUT: "0", MISAKA_TELEMETRY: "1" };
  for (const probe of [false, true]) {
    const env = childEnvironment(bundle("good"), cwd, parent, probe);
    assert.equal(env.POWERSHELL_TELEMETRY_OPTOUT, "1");
    assert.equal(env.MISAKA_TELEMETRY, "0");
  }
  assert.equal(parent.POWERSHELL_TELEMETRY_OPTOUT, "0");
  assert.equal(parent.MISAKA_TELEMETRY, "1");
});

test("only exact canonical IPv4 loopback origins are eligible", () => {
  assert.equal(validateOrigin("http://127.0.0.1:34355"), "http://127.0.0.1:34355");
  for (const origin of ["http://localhost:3000", "http://0.0.0.0:4000", "http://127.0.0.1:0",
    "http://127.1:2000", "http://127.0.0.1:8080/f", "https://127.0.0.1:8000",
    "http://user@127.0.0.1:3999", "http://127.0.0.1:65000#s", "http://127.0.0.1:90000"]) {
    assert.throws(() => validateOrigin(origin));
  }
});

test("only the explicit development checkout supplies the service Python path", () => {
  const dev = { ...bundle("good"), cwd, developmentSource: cwd };
  assert.equal(childEnvironment(dev, cwd, {PYTHONPATH:"wrong"}).PYTHONPATH, cwd);
  assert.equal(childEnvironment(bundle("good"), cwd, {PYTHONPATH:"wrong"}).PYTHONPATH, undefined);
});

test("spawn strips credentials, environment code hooks, proxy credentials and Python overrides", () => {
  const env = childEnvironment(bundle("good"), cwd, {
    HOME: "/x", HTTP_PROXY: "private", OPENAI_API_KEY: "private", PYTHONPATH: "/evil",
    NODE_OPTIONS: "--require=evil", ELECTRON_RUN_AS_NODE: "1", MISAKA_HOME: "/bad"
  });
  assert.equal(env.MISAKA_HOME, cwd);
  assert.equal(env.PYTHONNOUSERSITE, "1");
  assert.doesNotMatch(JSON.stringify(env), /private|evil|ELECTRON_RUN_AS_NODE|bad/);
  assert.equal(env.HOME, "/x");
});

test("only the named Step gateway reference reaches the service, never an install probe", async t => {
  const source = { STEP_5_API: "fixture-local", STEP_5_API_URL: "forbidden", STEP_5_API_KEY: "forbidden",
    OPENAI_API_KEY: "forbidden", MISAKA_MODEL: "forbidden", HTTPS_PROXY: "forbidden" };
  const env = childEnvironment(bundle("good"), cwd, source);
  assert.equal(env.STEP_5_API, "fixture-local");
  assert.doesNotMatch(JSON.stringify(env), /forbidden/);
  assert.equal(childEnvironment(bundle("good"), cwd, source, true).STEP_5_API, undefined);
  assert.equal(childEnvironment(bundle("good"), cwd, { HOME: "private" }, true).HOME, cwd);
  const previous = process.env.STEP_5_API;
  t.after(() => {
    if (previous === undefined) delete process.env.STEP_5_API;
    else process.env.STEP_5_API = previous;
  });
  process.env.STEP_5_API = "fixture-local";
  for (const probe of [true, false]) {
    const service = await startManagedService(bundle(probe ? "no-secret" : "local-secret"), { home: cwd, probe });
    assert.doesNotMatch(JSON.stringify(service), /fixture-local/);
    await service.shutdown();
  }
});

for (const platform of ["linux", "darwin"]) {
  test(platform + " packaged tools use only native bundle paths", () => {
    const env = childEnvironment({ ...bundle("good"), runtime: cwd, platform }, cwd, { PATH: "/not-used" });
    assert.equal(env.PATH, [join(cwd, "tools"), "/usr/bin", "/bin"].join(":"));
    assert.equal(env.GIT_EXEC_PATH, join(cwd, "opt/conda/libexec/git-core"));
    assert.equal(env.GIT_TEMPLATE_DIR, join(cwd, "opt/conda/share/git-core/templates"));
    assert.equal(env.POPPLER_DATADIR, join(cwd, "opt/conda/share/poppler"));
    assert.equal(env.MISAKA_DESKTOP_SERVICE, undefined);
  });
}

test("hello confirms identity and version, fresh codes on reload, manager token stays private", async t => {
  const service = await startManagedService(bundle("good"), { home: cwd });
  t.after(() => service.shutdown());
  assert.equal(service.serverInstanceId, "abc".repeat(10) + "ff");
  assert.equal(await service.getPairCode(), "P".repeat(43));
  assert.equal(await service.getPairCode(), "Q".repeat(43));
  assert.equal(await service.pickDirectory(cwd), "grant1");
  assert.equal(await service.activity(), 2);
  assert.equal(await service.stopAll(), 0);
  assert.equal(await service.activity(), 0);
  assert.doesNotMatch(JSON.stringify(service), /MMMMMMMMMM|PPPPPPPPPP|QQQQQQQQQQ/);
  await service.shutdown();
  await service.exited;
  await assert.rejects(service.getPairCode());
});

for (const mode of ["timeout", "broken", "oversized", "exit", "wrong-id", "wrong-version", "old-api", "redirect"]) {
  test("rejects failed handshake " + mode, { timeout: 6000 }, async () => {
    await assert.rejects(startManagedService(bundle(mode), {
      home: cwd, timeoutMs: mode === "timeout" ? 100 : 2000
    }), error => {
      assert.doesNotMatch(error.message, /private|MMMMMMMMMM|PPPPPPPPPP/);
      return true;
    });
  });
}
test("diagnostics exclude raw errors, home paths and credentials", () => {
  const report = diagnosticText("boot", "0.1.0", new Error("private key and /home/user"));
  assert.match(report, /boot/);
  assert.doesNotMatch(report, /private|home|user|key/);
});

test("console suppression marker is limited to Windows desktop service children", () => {
  const child = childEnvironment(bundle("good"), cwd, { MISAKA_DESKTOP_SERVICE: "spoof" });
  assert.equal(child.MISAKA_DESKTOP_SERVICE, process.platform === "win32" ? "1" : undefined);
});

test("native service restarts with a fresh identity, preserved local project and no stale listener", {
  skip: !process.env.MISAKA_DEV_AGENT_DIR && "Requires a local agent interpreter."
}, async t => {
  const root = mkdtempSync(join(tmpdir(), "本机 服务 "));
  t.after(() => rmSync(root, { force: true, recursive: true, maxRetries: 3 }));
  const home = join(root, "配置"), ui = join(root, "界面");
  mkdirSync(ui);
  writeFileSync(join(ui, "index.html"), "<!doctype html>内测");
  const native = developmentBundle(process.env.MISAKA_DEV_AGENT_DIR, ui);
  let first;
  for (const create of [true, false]) {
    const service = await startManagedService(native, { home, probe: true });
    try {
      assert.notEqual(service.serverInstanceId, first);
      first = service.serverInstanceId;
      const origin = service.origin;
      const headers = { Origin: origin, "Content-Type": "application/json", Connection: "close" };
      const code = await service.getPairCode();
      const pair = await fetch(origin + "/api/pair", { method: "POST", headers, body: JSON.stringify({ code }) });
      assert.equal(pair.status, 200);
      headers.Authorization = "Bearer " + (await pair.json()).token;
      const url = origin + "/api/v1/workspaces";
      if (create) {
        assert.equal((await fetch(url, { headers, method: "POST", body: JSON.stringify({ name: "本机 甲" }) })).status, 200);
      }
      const rows = (await (await fetch(url, { headers })).json()).workspaces;
      assert.deepEqual(rows.map(row => row.name), ["本机 甲"]);
      assert.equal(await service.activity(), 0);
    } finally {
      await service.shutdown();
    }
    await assert.rejects(fetch(service.origin + "/", { signal: AbortSignal.timeout(2000) }));
  }
});
