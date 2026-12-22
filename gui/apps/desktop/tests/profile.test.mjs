import { test } from "node:test";
import assert from "node:assert/strict";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { selectProfile } from "../dist/profile.js";

test("packaged internal build ignores environment and never selects the CLI profile", () => {
  const userData = join(tmpdir(), "Misaka");
  const legacy = join(tmpdir(), "existing", ".misaka");
  assert.equal(selectProfile(true, userData, legacy), join(userData, "MisakaHome"));
  assert.equal(selectProfile(true, userData, undefined), join(userData, "MisakaHome"));
});

test("developer launch requires explicit absolute profile", () => {
  const home = join(tmpdir(), "临时 测试");
  assert.equal(selectProfile(false, "", home), home);
  assert.throws(() => selectProfile(false, "", "../.misaka"));
  assert.throws(() => selectProfile(false, "", undefined));
});
