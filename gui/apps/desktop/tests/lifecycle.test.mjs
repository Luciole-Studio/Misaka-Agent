import { test } from "node:test";
import assert from "node:assert/strict";
import { requestExit } from "../dist/lifecycle.js";

for (const [active, decision, expected] of [[0, "cancel", "quit"], [1, "background", "background"],
    [1, "cancel", "cancel"], [2, "stop", "quit"]]) {
  test(`active=${active} decision=${decision} -> ${expected}`, async () => {
    let stopped = false;
    const result = await requestExit({
      activity: async () => stopped ? 0 : active,
      stopAll: async () => { stopped = true; return 1; }
    }, async n => { assert.equal(n, active); return decision; });
    assert.equal(result, expected);
    assert.equal(stopped, decision === "stop");
  });
}

test("timeout never confirms stop or repeats the stop request", async () => {
  let attempts = 0;
  const result = await requestExit({ activity: async () => 2, stopAll: async () => ++attempts },
    async () => "stop", 20);
  assert.equal(result, "unconfirmed");
  assert.equal(attempts, 1);
});

test("failed activity check, mismatched owner or rejected stop fail closed", async () => {
  assert.equal(await requestExit({ activity: async () => { throw new Error(); } }, async () => "stop"), "unconfirmed");
  assert.equal(await requestExit({ activity: async () => 2, stopAll: async () => { throw new Error(); } },
    async () => "stop"), "unconfirmed");
});

test("lost or stale stop acknowledgement never reports quit", async () => {
  for (const active of [undefined, NaN, -1, 0.1, "0", false]) {
    assert.equal(await requestExit({ activity: async () => active }, async () => "stop"), "unconfirmed");
  }
  let checks = 0;
  assert.equal(await requestExit({
    activity: async () => ++checks === 1 ? 1 : 2, stopAll: async () => 0
  }, async () => "stop", 10), "unconfirmed");
  assert.ok(checks >= 2);
});
