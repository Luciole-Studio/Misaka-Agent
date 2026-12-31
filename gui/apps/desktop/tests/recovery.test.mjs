import { test } from "node:test";
import assert from "node:assert/strict";
import { mkdtempSync, mkdirSync, readdirSync, readFileSync, rmSync, statSync, symlinkSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { DesktopState, protectedStorage } from "../dist/state.js";

function fixture(t) {
  const root = mkdtempSync(join(tmpdir(), "misaka-ui-"));
  t.after(() => rmSync(root, { recursive: true, force: true }));
  for (const dir of ["profile", "other", "ui"]) mkdirSync(join(root, dir));
  const ui = join(root, "ui");
  const open = (name = "profile") => new DesktopState(ui, join(root, name));
  return { root, ui, open };
}

const id = "6929c832-a21e-4fa7-aa99-db2e9b97dcbe";
test("archived sessions and queued drafts are scoped, validated, and removable", t => {
  const { open } = fixture(t);
  const archive = "misaka:archive:abc", queued = "queue:abc:session:session-32", choice = "queuechoice:abc:session:session-32";
  const state = open();
  state.save(archive, JSON.stringify(["session-32"]));
  state.save(queued, "下一条");
  state.save(choice, JSON.stringify({ mode: "input", sourceIds: [] }));
  assert.deepEqual(open().load(), state.load());
  for (const [key, value] of [[archive, '["../x"]'], [archive, "{}"], [queued, "STEP_5_API=private"],
      [queued, "长".repeat(32001)], [choice, '{"token":"raw"}'], ["queue:x:home:", "x"]]) {
    assert.throws(() => state.save(key, value));
  }
  for (const key of [archive, queued, choice]) state.save(key, "");
  assert.deepEqual(open().load(), {});
});

test("Linux without a secret service uses memory and never erases existing encrypted data", t => {
  const { ui, root } = fixture(t);
  const strong = { isEncryptionAvailable: () => true, getSelectedStorageBackend: () => "gnome_libsecret",
    encryptString: text => Buffer.from(text.split("").reverse().join("")),
    decryptString: bytes => bytes.toString().split("").reverse().join("") };
  const open = codec => new DesktopState(ui, join(root, "profile"), codec);
  assert.equal(protectedStorage(strong, "darwin"), strong);
  const state = open(protectedStorage(strong, "linux"));
  state.save("draft:new:home:", "范例");
  const file = join(ui, readdirSync(ui)[0]);
  const before = readFileSync(file);
  assert.doesNotMatch(before.toString(), /范例/);
  for (const poor of [{ ...strong, isEncryptionAvailable: () => false },
    { ...strong, getSelectedStorageBackend: () => "basic_text" },
    { ...strong, getSelectedStorageBackend: () => "unknown" }]) {
    const codec = protectedStorage(poor, "linux");
    assert.equal(codec, null);
    const state = open(codec);
    state.save("draft:new:home:", "临时草稿");
    assert.equal(state.load()["draft:new:home:"], "临时草稿");
    assert.deepEqual(readFileSync(file), before);
    assert.deepEqual(open(codec).load(), {});
  }
  assert.equal(open(strong).load()["draft:new:home:"], "范例");
});
test("restarting restores only this profile's validated drafts, choices, receipt ids and navigation", t => {
  const { open } = fixture(t);
  const entries = {
    "draft:new:home:": "未发送的中文段落",
    "draft:abc:session:session-32": "保存前请核对",
    "choice:abc:study:run-01": JSON.stringify({ mode: "research", sourceIds: ["source-1"] }),
    "pending:session-32": id, "research:abc": id, "research:run:run-01": id,
    "misaka:workspace": "abc", "misaka:view": JSON.stringify({ kind: "session", id: "session-32" }),
    "misaka:sidebar": "closed"
  };
  const state = open();
  for (const [key, value] of Object.entries(entries)) state.save(key, value);
  assert.deepEqual(open().load(), entries);
  assert.deepEqual(open("other").load(), {});
  open().save("pending:session-32", "");
  assert.equal(open().load()["pending:session-32"], undefined);
});

test("desk recovery keeps the workspace reference only", t => {
  const { open } = fixture(t);
  const state = open();
  const view = JSON.stringify({ kind: "desk", id });
  state.save("misaka:view", view);
  assert.throws(() => state.save("misaka:view", JSON.stringify({ kind: "desk", id, note: "正文" })));
  assert.throws(() => state.save("misaka:view", JSON.stringify({ kind: "desk", id: "../private" })));
  assert.throws(() => state.save("draft:abc:desk:" + id, "正文"));
  assert.deepEqual(open().load(), { "misaka:view": view });
  assert.deepEqual(open("other").load(), {});
});

test("unexpected keys, credential fields, bad ids, oversized drafts and malformed choices never reach disk", t => {
  const { open } = fixture(t);
  const state = open();
  for (const [key, value] of [
    ["pair", id], ["misaka:token", id], ["../draft:bad", "bad"], ["__proto__", "bad"],
    ["misaka:sidebar", "secret"], ["misaka:view", '{"kind":"study","id":"x","apiKey":"x"}'],
    ["draft:x:home:", "Bearer " + "D".repeat(43)], ["pending:../x", id], ["pending:user", "secret"],
    ["draft:x:home:", "x".repeat(32001)], ["draft:x:home:", null], ["research:run:x", "{}"],
    ["choice:x:home:", '{"mode":"x","sourceIds":[]}'], ["choice:x:home:", '{"sourceIds":[],"token":"x"}']
  ]) assert.throws(() => state.save(key, value));
  assert.deepEqual(open().load(), {});
});

test("private atomic file, invalid data ignored, symlink cannot redirect or disclose another file", t => {
  const { open, root, ui } = fixture(t);
  const state = open();
  state.save("misaka:sidebar", "closed");
  const file = join(ui, readdirSync(ui)[0]);
  if (process.platform !== "win32") assert.equal(statSync(file).mode & 0o077, 0);
  writeFileSync(file, "{");
  assert.deepEqual(open().load(), {});
  if (process.platform === "win32") return;
  rmSync(file);
  const outside = join(root, "other", "private");
  writeFileSync(outside, '{"misaka:sidebar":"open"}');
  symlinkSync(outside, file);
  assert.deepEqual(open().load(), {});
  open().save("misaka:sidebar", "closed");
  assert.equal(readFileSync(outside, "utf8"), '{"misaka:sidebar":"open"}');
});
test("only supported theme IDs and text sizes persist", t => {
  const { open }=fixture(t);
  const state=open();
  for (const key of ["dark","light","claude-light","codex-dark","forest-dark"]) state.save("misaka:theme",key);
  state.save("misaka:density","comfortable");
  assert.deepEqual(open().load(),{"misaka:theme":"forest-dark","misaka:density":"comfortable"});
  assert.throws(()=>state.save("misaka:theme","javascript:alert(1)"));
  assert.throws(()=>state.save("misaka:density","extra-large"));

  // Custom theme extension keys (ext:<id>:<mode> + misaka:custom-theme)
  state.save("misaka:theme", "ext:flexoki:light");
  const customTheme = JSON.stringify({
    id: "flexoki",
    label: "Flexoki",
    mode: "light",
    uiFont: "serif",
    codeFont: "mono",
    tokens: {
      light: { "surface-0": "#fffcf0", "text-main": "#100f0f", "shadow-catch": "transparent" },
      dark: { "surface-0": "#100f0f", "text-main": "#cecdc3", overlay: "#00000099" },
    },
  });
  state.save("misaka:custom-theme", customTheme);
  assert.equal(open().load()["misaka:theme"], "ext:flexoki:light");
  assert.equal(open().load()["misaka:custom-theme"], customTheme);
  state.save("misaka:custom-theme", "");
  assert.equal(open().load()["misaka:custom-theme"], undefined);

  assert.throws(() => state.save("misaka:theme", "ext:../bad:light"));
  assert.throws(() =>
    state.save(
      "misaka:custom-theme",
      JSON.stringify({ id: "bad", label: "x", mode: "light", tokens: { light: { "surface-0": "url(javascript:1)" }, dark: {} } }),
    ),
  );
});

test("bound members and methods persist with old choices while unknown or oversized options are rejected", t => {
  const { open } = fixture(t);
  const key = "choice:abc:session:session-32";
  const legacy = { mode: "research", sourceIds: ["s1"] };
  const method = { id: "gh-test", role: "总管", version: "1.2.3", title: "史料互证", digest: "a".repeat(64) };
  const storeSkill = {
    id: "github:@team/research/arxiv-brief",
    role: "总管",
    version: "bundled",
    title: "arxiv-brief",
    digest: "sha256:0123456789abcdef",
  };
  const options = { deep: true, members: ["甲","乙","丙"], methods: [method] };
  const state = open();
  const encode = options => JSON.stringify({ ...legacy, options });
  state.save(key, JSON.stringify(legacy));
  assert.deepEqual(JSON.parse(open().load()[key]), legacy);
  state.save(key, encode(options));
  state.save(key, encode({ ...options, methods: [storeSkill] }));
  assert.deepEqual(JSON.parse(open().load()[key]), { ...legacy, options: { ...options, methods: [storeSkill] } });
  for (const invalid of [
    null, { ...options, deep: 1 }, { ...options, model: "other" }, { ...options, members: ["a","b","c","d"] },
    { ...options, members: [1] }, { ...options, methods: Array(5).fill(method) },
    ...[{extra:true},{digest:"short"},{title:"a".repeat(257)},{id:"../path"},{id:"bad id"},{id:"bad\n"},{id:"x".repeat(257)},{id:"official/../bad"},{role:null},{version:""}]
      .map(changes=>({ ...options, methods:[{ ...method,...changes }] }))
  ]) assert.throws(() => state.save(key, encode(invalid)));
  state.save(key, encode(options));
  assert.deepEqual(JSON.parse(open().load()[key]), { ...legacy, options });
  state.save("queuechoice:abc:session:session-32", encode(options));
  assert.equal(open().load()["queuechoice:abc:session:session-32"], encode(options));
});
