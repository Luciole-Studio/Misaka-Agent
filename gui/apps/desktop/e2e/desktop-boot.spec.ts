import { expect, test, _electron as electron } from "@playwright/test";
import { existsSync, mkdtempSync, mkdirSync, readFileSync, readdirSync, realpathSync, rmSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { resolve, join } from "node:path";
import { createServer } from "node:http";
import { createRequire } from "node:module";
import { once } from "node:events";
import { spawn } from "node:child_process";

function fixture(area?: string) {
  if (area) mkdirSync(area, { recursive: true });
  const root = realpathSync.native(area ?? mkdtempSync(join(tmpdir(), "msa ")));
  const home = join(root, "新用户 甲");
  const web = join(root, "界面 文件");
  const selected = join(root, "项目 乙");
  [home, web, selected].forEach(dir => mkdirSync(dir));
  writeFileSync(join(web, "index.html"), '<!doctype html><meta charset="utf-8"><title>离线示例</title><main>核对原文</main>');
  const env: Record<string, string> = {
    HOME: root, USERPROFILE: root, XDG_CONFIG_HOME: join(root, "config"), XDG_CACHE_HOME: join(root, "cache"),
    MISAKA_HOME: home, MISAKA_DEV_UI_DIR: web
  };
  for (const key of ["SYSTEMROOT", "WINDIR", "COMSPEC", "PATHEXT", "DISPLAY", "XAUTHORITY",
    "LD_LIBRARY_PATH", "MISAKA_DEV_FILE_LOCK", "LANG", "TMPDIR", "TMP", "TEMP"]) {
    if (process.env[key]) env[key] = process.env[key]!;
  }
  env.PATH = process.platform === "win32" ? join(env.SYSTEMROOT, "System32") : "/usr/bin:/bin";
  env.MISAKA_DEV_AGENT_DIR = resolve(process.env.MISAKA_DEV_AGENT_DIR ?? "../../..");
  if (process.env.MISAKA_DEV_PYTHON) env.MISAKA_DEV_PYTHON = resolve(process.env.MISAKA_DEV_PYTHON);
  return { root, selected, env };
}

const args = [".", "--disable-gpu", "--lang=zh-CN"];
const chromiumSandbox = true;

test("cleanMachineBoot — private handshake, native grants, refresh, second launch and clean shutdown", async () => {
  const { env, selected, root } = fixture();
  env.STEP_5_API = "fixture-only-never-sent";
  expect(env.MISAKA_DEV_AGENT_DIR, "Provide the absolute path to the test Agent checkout").toBeTruthy();
  const instance = await electron.launch({ args, env, chromiumSandbox, timeout: 20000 });
  const main = instance.process();
  try {
    const page = await instance.firstWindow();
    await expect(page.getByText("核对原文", { exact: true })).toBeVisible({ timeout: 50000 });
    expect(await instance.evaluate(() => "STEP_5_API" in process.env)).toBe(false);
    const origin = new URL(page.url()).origin;
    expect(origin).toMatch(/^http:\/\/127\.0\.0\.1:\d+$/);
    const exposed = await page.evaluate(() => ({
      methods: Object.keys((window as any).misakaDesktop).sort(),
      hasNode: "require" in window || "process" in window,
      url: location.href, storage: localStorage.length + sessionStorage.length
    }));
    expect(exposed).toEqual({ methods: ["chooseDirectory", "getPairCode", "loadState", "maintenance", "openAuthorization", "openBrowser", "saveState", "skin", "updates"],
      hasNode: false, url: origin + "/", storage: 0 });
    const preferences = await instance.evaluate(({ BrowserWindow, app }) => {
      const contents = BrowserWindow.getAllWindows()[0].webContents;
      const p = (contents as typeof contents & { getLastWebPreferences(): Electron.WebPreferences }).getLastWebPreferences();
      return [p?.contextIsolation, p?.nodeIntegration, p?.sandbox, p?.webSecurity, app.commandLine.hasSwitch("no-sandbox")];
    });
    expect(preferences).toEqual([true, false, true, true, false]);

    await instance.evaluate(({ dialog, shell }, selected) => {
      dialog.showOpenDialog = async () => ({ canceled: false, filePaths: [selected] });
      shell.openExternal = async url => { (globalThis as any).opened = url; };
    }, selected);
    const dataURL = "data:image/png;base64," + readFileSync("build/brand-icon.png").toString("base64");
    expect(await page.evaluate(async image => {
      const api = (window as any).misakaDesktop;
      await api.skin(image);
      await api.saveState("misaka:locale","ja");
      await api.openAuthorization("https://github.com/login/device");
      const status = await api.updates("status");
      return [status.current, status.network, status.platform, status.signature, await api.skin() === image];
    }, dataURL)).toEqual([JSON.parse(readFileSync("package.json","utf8")).version, false, process.platform, "development", true]);
    expect(await instance.evaluate(() => (globalThis as any).opened)).toBe("https://github.com/login/device");
    expect(await instance.evaluate(({ Menu }) => Menu.getApplicationMenu()?.items.some(it=>it.label==="ヘルプ"))).toBe(true);
    await expect(page.evaluate(() => (window as any).misakaDesktop.openAuthorization("https://example.org/"))).rejects.toThrow();
    const result = await page.evaluate(async () => {
      const api = (window as any).misakaDesktop;
      const code = await api.getPairCode();
      const pair = () => fetch("/api/pair", {
        method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ code })
      });
      const response = await pair();
      const { token } = await response.json();
      const headers = { Authorization: "Bearer " + token, "Content-Type": "application/json" };
      const hello = await (await fetch("/api/hello", { headers })).json();
      const directory = await api.chooseDirectory();
      const preview = await (await fetch("/api/v1/workspaces/preview", {
        method: "POST", headers, body: JSON.stringify({ directory })
      })).json();
      await api.openBrowser();
      return {
        codeStatus: response.status, usedStatus: (await pair()).status, supports: hello.apiMajors,
        grantOnly: directory !== preview.path && !!preview.grant, name: preview.name
      };
    });
    expect(result).toEqual({ codeStatus: 200, usedStatus: 401, supports: [1], grantOnly: true, name: "项目 乙" });
    expect(await instance.evaluate(() => (globalThis as any).opened)).toBe(origin);
    const output = join(root, "导出 研究.md");
    await instance.evaluate(({ BrowserWindow }, file) => {
      BrowserWindow.getAllWindows()[0].webContents.session.once("will-download", (_event, item) => item.setSavePath(file));
    }, output);
    await page.evaluate(() => {
      const a = document.createElement("a");
      a.href = URL.createObjectURL(new Blob(["# 研究笔记"], { type: "text/markdown" }));
      a.download = "研究笔记.md";
      a.click();
    });
    await expect.poll(() => existsSync(output) && readFileSync(output, "utf8")).toBe("# 研究笔记");
    await page.reload();
    expect(await page.evaluate(async () => {
      const code = await (window as any).misakaDesktop.getPairCode();
      const res = await fetch("/api/pair", {
        method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ code })
      });
      return res.status;
    })).toBe(200);
    await page.evaluate(() => { location.assign("file:///not-authorized"); window.open("javascript:void(0)"); });
    expect(page.url()).toBe(origin + "/");
    expect(instance.windows()).toHaveLength(1);
    await instance.evaluate(({ BrowserWindow }) => BrowserWindow.getAllWindows()[0].hide());
    const second = spawn(createRequire(resolve("package.json"))("electron"), args, {
      env, stdio: "ignore", windowsHide: true
    });
    expect((await once(second, "exit"))[0]).toBe(0);
    await expect.poll(() => instance.evaluate(({ BrowserWindow }) => BrowserWindow.getAllWindows()[0].isVisible())).toBe(true);
    expect(page.url()).toBe(origin + "/");
    await instance.close();
    await expect(fetch(origin + "/", { signal: AbortSignal.timeout(2000) })).rejects.toThrow();
  } finally {
    if (main.exitCode === null) await instance.close();
    rmSync(root, { recursive: true, force: true, maxRetries: 3 });
  }
});

test("explicit external development service has no native bridge and outlives the window", async () => {
  const { env, root } = fixture();
  const server = createServer((_, res) => {
    res.writeHead(200, { "Content-Type": "text/html", "Content-Security-Policy": "default-src 'none'" });
    res.end("<main>External</main>");
  });
  server.listen(0, "127.0.0.1");
  await once(server, "listening");
  const address = server.address();
  if (!address || typeof address === "string") throw new Error();
  env.MISAKA_DEV_ORIGIN = "http://127.0.0.1:" + address.port;
  try {
    const instance = await electron.launch({ args, env, chromiumSandbox, timeout: 20000 });
    try {
      const page = await instance.firstWindow();
      await expect(page.getByText("External")).toBeVisible();
      expect(await page.evaluate(() => "misakaDesktop" in window)).toBe(false);
    } finally { await instance.close(); }
    expect((await fetch(env.MISAKA_DEV_ORIGIN)).status).toBe(200);
  } finally {
    server.close();
    rmSync(root, { recursive: true, force: true, maxRetries: 3 });
  }
});


test("health check uses a temporary profile, returns failure for missing UI, never changes user data", async () => {
  const { env, root } = fixture();
  try {
    const executable = createRequire(resolve("package.json"))("electron");
    const run = async () => {
      const child = spawn(executable, [...args, "--misaka-verify-install"], { env, stdio: "ignore" });
      return (await once(child, "exit"))[0];
    };
    expect(await run()).toBe(0);
    rmSync(join(env.MISAKA_DEV_UI_DIR, "index.html"));
    expect(await run()).toBe(1);
    expect(readdirSync(env.MISAKA_HOME)).toEqual([]);
  } finally {
    rmSync(root, { recursive: true, force: true, maxRetries: 3 });
  }
});

function configureProvider(home: string, port: number) {
  writeFileSync(join(home, "models.json"), JSON.stringify({ providers: { fixture: {
    baseUrl: "http://127.0.0.1:" + port, api: "anthropic-messages", apiKey: "fixture-only",
    models: [{ id: "fixture-model", name: "Fixture", reasoning: false, input: ["text"],
      contextWindow: 200000, maxTokens: 1024, cost: { input: 0, output: 0, cacheRead: 0, cacheWrite: 0 } }]
  } } }));
  writeFileSync(join(home, "settings.json"), JSON.stringify({
    defaultProvider: "fixture", defaultModel: "fixture-model", retry: { enabled: false }
  }));
}

test("authorized /goal advances with no visible window and reattaches without rebilling", async ({}, info) => {
  test.setTimeout(120000);
  const { env } = fixture(info.outputPath("profile"));
  const prompts: string[] = [];
  let release!: () => void;
  const gate = new Promise<void>(resolve => { release = resolve; });
  const provider = createServer(async (req, res) => {
    let body = "";
    req.setEncoding("utf8");
    for await (const chunk of req) body += chunk;
    const attempt = prompts.push(body);
    if (attempt === 1) await gate;
    const text = attempt === 1 ? "名册记载在册一百户 [1:2]。有遗漏。" : "一百户仅为在册数，登记范围尚需核实 [1:2]。";
    const events = [
      { type: "message_start", message: { id: "fixture-" + attempt, type: "message", role: "assistant",
        content: [], model: "fixture-model", stop_reason: null, stop_sequence: null,
        usage: { input_tokens: 10, output_tokens: 0 } } },
      { type: "content_block_start", index: 0, content_block: { type: "text", text: "" } },
      { type: "content_block_delta", index: 0, delta: { type: "text_delta", text } },
      { type: "content_block_stop", index: 0 },
      { type: "message_delta", delta: { stop_reason: "end_turn", stop_sequence: null }, usage: { output_tokens: 12 } },
      { type: "message_stop" }
    ];
    res.writeHead(200, { "Content-Type": "text/event-stream" });
    res.end(events.map(event => "event: " + event.type + "\ndata: " + JSON.stringify(event) + "\n\n").join(""));
  });
  provider.listen(0, "127.0.0.1");
  await once(provider, "listening");
  const address = provider.address();
  if (!address || typeof address === "string") throw new Error("Loopback provider unavailable");
  configureProvider(env.MISAKA_HOME, address.port);
  const instance = await electron.launch({ args, env, chromiumSandbox, timeout: 20000 });
  const main = instance.process();
  try {
    const page = await instance.firstWindow();
    await expect(page.getByText("核对原文", { exact: true })).toBeVisible({ timeout: 50000 });
    const origin = new URL(page.url()).origin;
    const connect = async () => {
      const code = await page.evaluate(() => (window as any).misakaDesktop.getPairCode());
      const pair = await fetch(origin + "/api/pair", { method: "POST", headers: { Origin: origin,
        "Content-Type": "application/json" }, body: JSON.stringify({ code }) });
      expect(pair.status).toBe(200);
      const { token } = await pair.json();
      return async (path: string, data?: object) => {
        const response = await fetch(origin + (path === "hello" ? "/api/hello" : "/api/v1/" + path), { method: data ? "POST" : "GET",
          headers: { Origin: origin, "Content-Type": "application/json", Authorization: "Bearer " + token },
          body: JSON.stringify(data) });
        if (!response.ok) throw Error(path + " " + response.status + " " + await response.text());
        return response.json();
      };
    };
    const call = await connect();
    const server = (await call("hello")).serverInstanceId;
    expect(server).toBeTruthy();
    const workspace = await call("workspaces", { name: "后台目标" });
    const path = "workspaces/" + workspace.id;
    const sample = await call(path + "/desk", { action: "sample", requestId: crypto.randomUUID(),
      revision: (await call(path + "/desk")).revision });
    const source = (await call(path + "/materials")).materials.find((s: { id: string }) => s.id === sample.sampleId);
    const goal = await call("goals", { workspaceId: workspace.id, requestId: crypto.randomUUID(), objective: "核对名册登记范围" });
    const id = "goals/" + goal.id;
    const confirm = { action: "confirm", requestId: crypto.randomUUID(), expectedVersion: goal.version,
      expectedAuthVersion: goal.authVersion, budgetCap: 4, closeoutReserve: 1, authScope: {
        allowSupplement: true, tools: ["read"], models: ["fixture/fixture-model"], mode: "standard",
        materials: [{ sourceId: source.id, sourceVersion: source.sourceVersion, ranges: [{ first: 1, last: 4 }] }]
      } };
    expect(prompts).toHaveLength(0);
    await call(id + "/commands", confirm);
    await expect.poll(() => prompts.length, { timeout: 25000 }).toBe(1);
    expect((await call(id)).status).toBe("running");
    const visible = () => instance.evaluate(({ BrowserWindow }) => BrowserWindow.getAllWindows().filter(w => w.isVisible()).length);
    await instance.evaluate(({ dialog, BrowserWindow }) => {
      (globalThis as any).dialogCalls = 0;
      dialog.showMessageBox = async () => {
        (globalThis as any).dialogCalls++;
        return { response: 2, checkboxChecked: false };
      };
      BrowserWindow.getAllWindows()[0].close();
    });
    await expect.poll(visible).toBe(0);
    expect(await instance.evaluate(() => (globalThis as any).dialogCalls)).toBe(0);
    expect(main.exitCode).toBeNull();
    // No polling or renderer interaction may be needed to schedule the revision.
    release();
    await expect.poll(() => prompts.length, { timeout: 25000 }).toBe(2);
    expect(prompts[1]).toContain("名册记载在册一百户");
    await expect.poll(async () => (await call(id)).blocker, { timeout: 25000 }).toBe("awaiting_verification");
    const hidden = await call(id);
    expect(hidden).toMatchObject({ status: "waiting_decision", budgetSpent: 2 });
    expect(hidden.runIds).toHaveLength(2);
    expect(await visible()).toBe(0);
    const second = spawn(createRequire(resolve("package.json"))("electron"), args, { env, stdio: "ignore", windowsHide: true });
    expect((await once(second, "exit"))[0]).toBe(0);
    await expect.poll(visible).toBe(1);
    const reconnect = await connect();
    expect((await reconnect("hello")).serverInstanceId).toBe(server);
    const resumed = await reconnect(id);
    expect(resumed).toMatchObject({ id: goal.id, runIds: hidden.runIds, budgetSpent: 2 });
    expect((await reconnect(id + "/commands", confirm)).idempotentReplay).toBe(true);
    const desk = await reconnect(path + "/desk");
    expect(desk.runs).toHaveLength(2);
    const run = desk.runs[0];
    const edition = run.versions[0];
    expect(edition.body).toContain("一百户仅为在册数");
    const receipts = desk.runs.flatMap((row: { receipts: unknown[] }) => row.receipts);
    expect(receipts).toHaveLength(2);
    await reconnect(path + "/desk", { action: "revise", revision: desk.revision, requestId: crypto.randomUUID(),
      runId: run.id, version: edition.number, body: edition.body, checks: [{ page: 2, quote: "在册一百户",
        paragraphId: edition.paragraphs[0].id, relation: "support", reason: "名册只记在册户。" }] });
    const current = await reconnect(id);
    const verified = await reconnect(id + "/commands", { action: "verify", requestId: crypto.randomUUID(),
      expectedVersion: current.version, expectedAuthVersion: current.authVersion, runId: run.id,
      edition: 2, item: "", reason: "重新打开后核对第二页登记口径。" });
    expect(verified).toMatchObject({ status: "achieved", budgetSpent: 2 });
    expect((await reconnect(path + "/desk")).runs[0].adopted).toBeNull();
    await instance.close();
    expect(main.exitCode).toBe(0);
    expect(prompts).toHaveLength(2);
    writeFileSync(info.outputPath("goal-evidence.json"), JSON.stringify({
      electronPid: main.pid, reopenPid: second.pid, goalId: goal.id, runIds: hidden.runIds,
      beforeClose: 1, whileHidden: hidden.budgetSpent, afterReconnect: resumed.budgetSpent,
      providerRequests: prompts.length, blocker: hidden.blocker, appExit: main.exitCode,
      serverInstanceId: server, finalStatus: verified.status, receipts: receipts.length, reviewedEdition: run.id + ":v2"
    }, null, 2));
  } finally {
    release();
    if (main.exitCode === null) main.kill();
    provider.closeAllConnections();
    provider.close();
  }
});

test("close a busy window, reopen the same task, cancel quit, then stop the worker exactly once", async () => {
  const { env, root } = fixture();
  let requests = 0;
  const provider = createServer((req, res) => {
    requests++;
    req.resume();
    res.writeHead(200, { "Content-Type": "text/event-stream" });
    const params = { questions: [{ header: "比较", question: "先看哪里？", multiSelect: false,
      options: [{ label: "A", description: "附录" }, { label: "B", description: "正文" }] }] };
    const events = [
      { type: "message_start", message: { id: "fixture", type: "message", role: "assistant", content: [],
        model: "fixture-model", stop_reason: null, stop_sequence: null, usage: { input_tokens: 1, output_tokens: 0 } } },
      { type: "content_block_start", index: 0, content_block: { type: "tool_use", id: "q1", name: "AskUserQuestion", input: {} } },
      { type: "content_block_delta", index: 0, delta: { type: "input_json_delta", partial_json: JSON.stringify(params) } },
      { type: "content_block_stop", index: 0 },
      { type: "message_delta", delta: { stop_reason: "tool_use", stop_sequence: null }, usage: { output_tokens: 1 } },
      { type: "message_stop" }
    ];
    res.end(events.map(event => `event: ${event.type}\ndata: ${JSON.stringify(event)}\n\n`).join(""));
  });
  provider.listen(0, "127.0.0.1");
  await once(provider, "listening");
  const address = provider.address();
  if (!address || typeof address === "string") throw new Error();
  configureProvider(env.MISAKA_HOME, address.port);
  const instance = await electron.launch({ args, env, chromiumSandbox, timeout: 20000 });
  const main = instance.process();
  try {
    const page = await instance.firstWindow();
    await expect(page.getByText("核对原文", { exact: true })).toBeVisible({ timeout: 50000 });
    const id = await page.evaluate(async () => {
      const code = await (window as any).misakaDesktop.getPairCode();
      const { token } = await (await fetch("/api/pair", {
        method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ code })
      })).json();
      const call = async (name: string, data?: unknown) => {
        const response = await fetch("/api/v1/" + name, { method: data ? "POST" : "GET",
          headers: { "Content-Type": "application/json", Authorization: "Bearer " + token }, body: JSON.stringify(data) });
        if (!response.ok) throw new Error("API failed: " + response.status + " " + name);
        return response.json();
      };
      const workspace = await call("workspaces", { name: "关闭窗口测试" });
      const session = await call("sessions", { workspaceId: workspace.id });
      (window as any).pendingQuestions = async () => (await call("interactions?workspaceId=" + workspace.id)).interactions;
      await call("sessions/" + session.id + "/commands", { action: "input", requestId: crypto.randomUUID(),
        ownerInstanceId: session.ownerInstanceId, revision: session.revision, text: "比较两份研究材料" });
      return session.id;
    });
    const question = () => page.evaluate(async () => (await (window as any).pendingQuestions())[0]?.sessionId);
    await expect.poll(question, { timeout: 25000 }).toBe(id);
    await instance.evaluate(({ dialog, BrowserWindow }) => {
      const choices = [0, 2, 1];
      dialog.showMessageBox = async () => {
        const choice = choices.shift() ?? 2;
        (globalThis as any).lastChoice = choice;
        return { response: choice, checkboxChecked: false };
      };
      BrowserWindow.getAllWindows()[0].close();
    });
    const visible = () => instance.evaluate(({ BrowserWindow }) => BrowserWindow.getAllWindows()[0].isVisible());
    await expect.poll(visible).toBe(false);
    const second = spawn(createRequire(resolve("package.json"))("electron"), args, { env, stdio: "ignore", windowsHide: true });
    expect((await once(second, "exit"))[0]).toBe(0);
    await expect.poll(visible).toBe(true);
    expect(await question()).toBe(id);
    await instance.evaluate(({ BrowserWindow }) => BrowserWindow.getAllWindows()[0].close());
    await expect.poll(() => instance.evaluate(() => (globalThis as any).lastChoice)).toBe(2);
    expect(await visible()).toBe(true);
    await instance.close();
    expect(requests).toBe(1);
  } finally {
    if (main.exitCode === null) main.kill();
    provider.closeAllConnections();
    provider.close();
    rmSync(root, { recursive: true, force: true, maxRetries: 3 });
  }
});

test("bundled workbench — automatic pairing, draft refresh, source navigation and Markdown export", async () => {
  const { env, root } = fixture();
  env.MISAKA_DEV_UI_DIR = resolve(process.env.MISAKA_E2E_WEB_DIR ?? "../web/dist");
  expect(existsSync(join(env.MISAKA_DEV_UI_DIR, "index.html")), "Build apps/web before testing the desktop").toBe(true);
  const instance = await electron.launch({ args, env, chromiumSandbox, timeout: 20000 });
  try {
    const page = await instance.firstWindow();
    const capture = async (name: string) => {
      const directory = process.env.MISAKA_E2E_SCREENSHOTS;
      if (!directory) return;
      mkdirSync(directory, { recursive: true });
      await page.evaluate(() => document.fonts.ready);
      await page.screenshot({ path: join(directory, name + ".png"), animations: "disabled" });
    };
    await instance.evaluate(({ BrowserWindow }) => BrowserWindow.getAllWindows()[0].setContentSize(1366, 768));
    await expect(page.getByRole("heading", { name: "欢迎使用 Misaka-Agent" })).toBeVisible({ timeout: 50000 });
    await page.waitForLoadState("domcontentloaded");
    const loadedFonts = await page.evaluate(async () => {
      const chinese = await document.fonts.load('490 29px "Noto Sans SC Variable"', "欢迎使用");
      const latin = await document.fonts.load('545 30px "Geist Variable"', "Misaka-Agent");
      return chinese.length > 0 && latin.length > 0;
    });
    expect(loadedFonts).toBe(true);
    await capture("desktop-home");
    await page.getByRole("button", { name: "外观与主题", exact: true }).click();
    await page.getByRole("button", { name: "浅色", exact: true }).click();
    await page.getByRole("button", { name: "完成", exact: true }).click();
    await page.getByRole("textbox").first().fill("未发出的草稿");
    await page.reload();
    await expect(page.getByRole("textbox").first()).toHaveValue("未发出的草稿");
    await expect(page.locator("html")).toHaveAttribute("data-theme","light");
    await page.getByRole("textbox").first().clear();
    await capture("desktop-light");
    await page.getByRole("button", { name: /地方志中的水灾记载/ }).first().click();
    await instance.evaluate(({ BrowserWindow }) => BrowserWindow.getAllWindows()[0].setContentSize(1440, 900));
    await page.getByRole("button", { name: "多窗", exact: true }).click();
    await expect(page.getByRole("region", { name: "多窗对照" })).toBeVisible();
    await capture("desktop-multi");
    await page.getByRole("button", { name: "专注", exact: true }).click();
    await page.getByRole("button", { name: /材料 1 · 第 12 页/ }).first().click();
    await expect(page.getByText(/七月初三/).last()).toBeVisible();
    await capture("desktop-source");
    await page.getByRole("button", { name: "关闭原文" }).click();
    const output = join(root, "示例笔记.md");
    await instance.evaluate(({ BrowserWindow }, file) => {
      BrowserWindow.getAllWindows()[0].webContents.session.once("will-download", (_event, item) => item.setSavePath(file));
    }, output);
    await page.getByRole("button", { name: "导出笔记" }).click();
    await expect.poll(() => existsSync(output) && readFileSync(output, "utf8")).toContain("来源");
    expect(await page.evaluate(() => sessionStorage.getItem("pair"))).toBeNull();
  } finally {
    await instance.close();
    rmSync(root, { recursive: true, force: true, maxRetries: 3 });
  }
});

test("full desktop restart restores a draft and pending receipt without carrying a pairing token", async () => {
  const { env, root } = fixture();
  const values = { "draft:new:home:": "待核对草稿", "pending:session-1": crypto.randomUUID() };
  const launch = () => electron.launch({ args, env, chromiumSandbox, timeout: 20000 });
  try {
    const first = await launch();
    try {
      const page = await first.firstWindow();
      await expect(page.getByText("核对原文", { exact: true })).toBeVisible({ timeout: 50000 });
      await page.evaluate(async entries => {
        const api = (window as any).misakaDesktop;
        for (const [key, value] of Object.entries(entries)) await api.saveState(key, value);
      }, values);
    } finally { await first.close(); }
    const next = await launch();
    try {
      const page = await next.firstWindow();
      await expect(page.getByText("核对原文", { exact: true })).toBeVisible({ timeout: 50000 });
      expect(await page.evaluate(() => (window as any).misakaDesktop.loadState())).toEqual(values);
    } finally { await next.close(); }
  } finally { rmSync(root, { recursive: true, force: true, maxRetries: 3 }); }
});
