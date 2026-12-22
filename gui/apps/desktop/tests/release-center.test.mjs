import { test } from "node:test";
import assert from "node:assert/strict";
import { mkdtempSync, mkdirSync, readFileSync } from "node:fs";
import { join } from "node:path";
import { tmpdir } from "node:os";
import { DesktopState } from "../dist/state.js";
import { childEnvironment } from "../dist/service-process.js";

test("desktop locale, skin metadata, action pins and pre-existing drafts survive restart", () => {
  const root = mkdtempSync(join(tmpdir(), "misaka-preferences-"));
  const open = () => new DesktopState(root, root);
  const state = open();
  const save = {
    "draft:new:home:": "author text",
    "misaka:theme": "forest-light",
    "misaka:locale": "ja",
    "misaka:skin": '{"opacity":0.14,"fit":"cover"}',
    "misaka:actionPins": '["study","docs.read","evidence-check"]'
  };
  for (const [key, value] of Object.entries(save)) state.save(key, value);
  assert.deepEqual(open().load(), save);
  for (const [key, value] of [
    ["misaka:locale", "fake"],
    ["misaka:actionPins", '["path/abc"]'],
    ["misaka:skin", '{"image":"file:///x"}'],
    ["misaka:skin", '{"image":"data:image/png;base64,demo"}']
  ]) {
    assert.throws(() => state.save(key, value));
  }
});
test("only an active Linux service gets the desktop keyring bus", () => {
  const env = { DBUS_SESSION_BUS_ADDRESS: "unix:path=/run/user/1234/bus", XDG_RUNTIME_DIR: "/run/user/1234" };
  const home = tmpdir();
  const live = childEnvironment({ platform: "linux" }, home, env);
  const probe = childEnvironment({ platform: "linux" }, home, env, true);
  assert.equal(live.DBUS_SESSION_BUS_ADDRESS, env.DBUS_SESSION_BUS_ADDRESS);
  assert.equal(live.XDG_RUNTIME_DIR, env.XDG_RUNTIME_DIR);
  assert.equal(probe.DBUS_SESSION_BUS_ADDRESS, undefined);
  assert.equal(probe.XDG_RUNTIME_DIR, undefined);
});
test("NSIS chooses a base directory and stages inside its per-build application area", () => {
  const nsi = readFileSync(new URL("../build/installer.nsi", import.meta.url), "utf8");
  assert.match(nsi, /MUI_PAGE_DIRECTORY/);
  assert.match(nsi, /MUI_LANGUAGE "Japanese"/);
  assert.match(nsi, /MUI_LANGUAGE "English"/);
  assert.doesNotMatch(nsi, /RMDir \/r "\$INSTDIR"/);
});
