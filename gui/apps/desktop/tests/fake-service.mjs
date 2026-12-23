import { createServer } from "node:http";
import assert from "node:assert/strict";
const mode = process.argv[2];
const id = "abc".repeat(10) + "ff";
const managerToken = "M".repeat(43);
if (mode === "exit") process.exit(1);
if (mode === "no-secret") assert.equal(process.env.STEP_5_API, undefined);
if (mode === "local-secret") assert.equal(process.env.STEP_5_API, "fixture-local");
let active = 2;
const server = createServer(async (req, res) => {
  const json = value => {
    res.setHeader("content-type", "application/json");
    res.end(JSON.stringify(value));
  };
  assert.equal(req.headers.authorization, "Bearer " + managerToken);
  let raw = "";
  for await (const chunk of req) raw += chunk;
  if (raw) assert.equal(req.headers.origin, "http://127.0.0.1:" + server.address().port);
  switch (req.url) {
    case "/api/hello":
      if (mode === "redirect") {
        res.writeHead(302, { Location: "/" }); res.end(); return;
      }
      return json({ apiMajors: [mode === "old-api" ? 0 : 1],
        agentVersion: mode === "wrong-version" ? "0.18.0" : "0.19.31",
        capabilities: ["events"], serverInstanceId: mode === "wrong-id" ? "mismatch" : id });
    case "/api/v1/pair-code":
      assert.deepEqual(JSON.parse(raw), { desktop: true });
      return json({ code: "Q".repeat(43) });
    case "/api/v1/workspaces/pick":
      assert.equal(JSON.parse(raw).directory, process.cwd());
      return json({ code: "grant1" });
    case "/api/v1/stop-all":
      assert.deepEqual(JSON.parse(raw), { confirm: true, serverInstanceId: id });
      active = 0;
      // fall through
    case "/api/v1/activity":
      return json({ active, serverInstanceId: id });
    default:
      res.writeHead(404); res.end();
  }
});
server.listen(0, "127.0.0.1", () => {
  const origin = "http://127.0.0.1:" + server.address().port;
  if (mode === "timeout") return;
  if (mode === "broken") return console.log("private");
  if (mode === "oversized") return process.stdout.write("private".repeat(7000));
  console.log(JSON.stringify({ origin, serverInstanceId: id, managerToken, pairCode: "P".repeat(43) }));
});
process.stdin.resume().on("end", () => server.close());
