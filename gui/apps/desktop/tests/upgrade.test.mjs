import { existsSync, mkdirSync, mkdtempSync, readFileSync, readdirSync, rmSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { execFileSync } from "node:child_process";
import { backupProfile, latestSnapshot, migrateProfile, openVersion } from "../dist/upgrade.js";
import { childEnvironment } from "../dist/service-process.js";
import { test } from "node:test";
import assert from "node:assert/strict";
const installer = readFileSync(new URL("../build/installer.nsi", import.meta.url), "utf8");

test("only the fresh program directory gets sandbox read access before extraction", () => {
  const create = installer.indexOf("CreateDirectoryW");
  const grant = installer.indexOf('"$SYSDIR\\icacls.exe" "$Stage" /grant "*S-1-15-2-1:(OI)(CI)(RX)"');
  const extract = installer.indexOf("File /r");
  assert.ok(create >= 0 && create < grant && grant < extract);
  assert.match(installer.slice(create, grant), /StrCmp \$0 0 prepareFailed/);
  assert.equal(installer.match(/icacls\.exe/gi)?.length, 1);
  assert.match(installer.slice(grant, extract), /Pop \$0\s+ClearErrors\s+$/);
});

test("self-check reports the child status without changing the installer exit code", () => {
  const check = installer.slice(installer.indexOf("--misaka-verify-install"), installer.indexOf("passed:"));
  assert.match(check, /StrCpy \$2 43\s+IntFmt \$ProbeCode "0x%08X" \$0/);
  assert.match(check, /StrCmp \$ProbeCode "0x80000003"/);
  assert.match(check, /SetErrorLevel \$2\s+Abort/);
  assert.equal(installer.match(/^LangString SandboxHint /gm)?.length, 3);
});

function profileFixture(t) {
  const root = mkdtempSync(join(tmpdir(), "旧版 用户 "));
  t.after(() => rmSync(root, { recursive: true, force: true }));
  const home = join(root, "MisakaHome");
  mkdirSync(home);
  const save = (dir, text) => writeFileSync(join(dir, "author.md"), text);
  const load = dir => readFileSync(join(dir, "author.md"), "utf8");
  save(home, "原稿");
  const current = "a".repeat(64);
  const next = "b".repeat(64);
  const handlers = {
    async migrate(source, candidate) {
      assert.notEqual(source, candidate);
      assert.notEqual(home, candidate);
      assert.equal(load(candidate), load(source));
    },
    async start() { return load(home); },
    async confirmRestore() { return false; }
  };
  return { root, home, save, load, handlers, current, next };
}

test("a manual backup can restore the same build without restoring old credentials", async t => {
  const {home, next, handlers, save, load, root} = profileFixture(t);
  await openVersion(home, next, handlers);
  const credentials = join(home, "credentials");
  mkdirSync(credentials);
  save(credentials, "old fixture");
  writeFileSync(join(home, ".env"), "old fixture");
  const member = join(home, "profiles/sisters/10032/credentials");
  mkdirSync(member, {recursive:true});
  save(member, "member old");
  assert.equal(latestSnapshot(home), undefined);
  const backup = await backupProfile(home, handlers.migrate);
  assert.equal(latestSnapshot(home), backup);
  assert.equal(existsSync(join(root, "manual-backups", backup, "credentials")),false);
  assert.equal(existsSync(join(root, "manual-backups", backup, ".env")),false);
  assert.equal(existsSync(join(root, "manual-backups", backup, "profiles/sisters/10032/credentials")),false);
  save(home, "新稿");
  save(credentials, "changed fixture");
  writeFileSync(join(home, ".env"), "changed fixture");
  save(member, "member changed");
  await assert.rejects(openVersion(home, next, handlers, "../" + backup));
  await assert.rejects(openVersion(home, next, handlers, backup));
  assert.equal(load(home), "新稿");
  const confirmRestore = async () => true;
  await assert.rejects(openVersion(home, next, {...handlers, confirmRestore,
    async start() { throw new Error("simulated failed restore"); }}, backup));
  assert.equal(load(home), "新稿");
  assert.equal(await openVersion(home,next,{...handlers,confirmRestore},backup), "原稿");
  assert.equal(load(credentials), "changed fixture");
  assert.equal(readFileSync(join(home,".env"),"utf8"), "changed fixture");
  assert.equal(load(member), "member changed");
  assert.equal(latestSnapshot(home), backup);
});

test("failed migration or startup restores the prior profile without writing to it", async t => {
  const { home, save, load, handlers, current, next } = profileFixture(t);
  assert.equal(await openVersion(home, current, handlers), "原稿");
  for (const failure of ["migrate", "start"]) {
    await assert.rejects(openVersion(home, next, {
      ...handlers,
      async migrate(source, candidate) {
        await handlers.migrate(source, candidate);
        save(candidate, "半完成");
        if (failure === "migrate") throw new Error("migration");
      },
      async start() { assert.equal(load(home), "半完成"); throw new Error("startup"); }
    }));
    assert.equal(load(home), "原稿");
    assert.equal(await openVersion(home, current, { ...handlers, migrate: assert.fail }), "原稿");
  }
});

test("an explicit rollback pairs an older build with its own data and retains newer drafts", async t => {
  const { home, save, load, handlers, current, next } = profileFixture(t);
  await openVersion(home, current, handlers);
  save(home, "正式原稿");
  mkdirSync(join(home, "credentials"));
  writeFileSync(join(home, "credentials", "test.txt"), "old profile only");
  await openVersion(home, next, handlers);
  save(home, "新版草稿");
  await assert.rejects(openVersion(home, current, handlers));
  assert.equal(load(home), "新版草稿");
  const restoring = { ...handlers, async confirmRestore() { return true; } };
  assert.equal(await openVersion(home, current, restoring), "正式原稿");
  assert.equal(existsSync(join(home, "credentials", "test.txt")), false);
  assert.equal(await openVersion(home, next, restoring), "新版草稿");
});

test("an interrupted directory swap is unwound before opening a profile", async t => {
  const { root, home, save, handlers, current, next } = profileFixture(t);
  await openVersion(home, current, handlers);
  save(home, "旧文件");
  const archive = join(root, "profile-backups"), name = "1234567890123-12345678-1234-1234-1234-123456789012-" + current;
  const { renameSync } = await import("node:fs");
  renameSync(home, join(archive, name));
  writeFileSync(join(root, "profile-switch.json"), JSON.stringify({ name, next }));
  assert.equal(await openVersion(home, current, handlers), "旧文件");
  assert.equal(existsSync(join(root, "profile-switch.json")), false);
  writeFileSync(join(root, "profile-switch.json"), JSON.stringify({ name: "../outside", next }));
  await assert.rejects(openVersion(home, current, handlers));
  assert.ok(readdirSync(home).includes("author.md"));
});

test("real SQLite migration preserves receipts, project identity and unchanged external grants", {
  skip: !process.env.MISAKA_DEV_AGENT_DIR && "Native migration needs a local agent interpreter."
}, async t => {
  const { home, handlers, current, next } = profileFixture(t);
  const cwd = process.env.MISAKA_DEV_AGENT_DIR;
  const program = process.env.MISAKA_DEV_PYTHON ??
    join(cwd, ".venv", process.platform === "win32" ? "Scripts/python.exe" : "bin/python");
  const bundle = { cwd, program };
  const run = script => execFileSync(program, ["-I", "-B", "-c", script], {
    cwd, env: childEnvironment(bundle, home, process.env, true)
  }).toString().trim();
  run(`
from pathlib import Path
from misaka.config import home
from misaka.serve import workspaces
root = home.path("desktop")
project = root / "projects" / "中文项目"
project.mkdir(parents=True)
with workspaces.catalog(root) as db:
    db.execute("INSERT INTO projects VALUES('id','name','key','date',?,?)",
               (str(project), workspaces._identity(project)))
    db.execute("INSERT INTO projects VALUES('other','outside','out','date',?,'unchanged')",
               (str(home.home().parent / 'other'),))
    db.execute("CREATE TABLE markers (status TEXT)")
    db.execute("INSERT INTO markers VALUES ('unknown')")
`);
  const ops = { ...handlers, migrate: (from, candidate) => migrateProfile(bundle, home, from, candidate) };
  await openVersion(home, current, ops);
  await openVersion(home, next, ops);
  assert.equal(run(`
from misaka.config import home
from misaka.serve import workspaces
root = home.path("desktop")
assert workspaces.workspace_path(root, "id").name == "中文项目"
with workspaces.catalog(root) as db:
    assert db.execute("SELECT identity FROM projects WHERE id='other'").fetchone()[0] == "unchanged"
    print(db.execute("SELECT status FROM markers").fetchone()[0])
`), "unknown");
  const snapshot = await backupProfile(home, ops.migrate);
  await openVersion(home, next, {...ops, confirmRestore: async () => true}, snapshot);
  assert.equal(run(`
from misaka.config import home
from misaka.serve import preferences, workspaces
root = home.path("desktop")
assert workspaces.workspace_path(root, "id").name == "中文项目"
assert preferences.effective("id").localOnly
print(preferences.effective("id").openLast)
`), "False");
  const catalog = join(home, "state/desktop/workspaces.db");
  writeFileSync(catalog, "broken");
  await assert.rejects(openVersion(home, "c".repeat(64), ops), /migration/);
  assert.equal(readFileSync(catalog, "utf8"), "broken");
});

test("installer stages a distinct version and requires a successful health check before activation", () => {
  assert.match(installer, /RequestExecutionLevel user/);
  assert.match(installer, /InstallDir "\$LOCALAPPDATA\\Programs\\Misaka"/);
  assert.ok(installer.includes('StrCpy $SlotPath "$Base\\${SLOT}"'));
  assert.ok(installer.includes('GetTempFileName $Stage "$Base"'));
  const probe = installer.indexOf("--misaka-verify-install");
  const activate = installer.indexOf('Rename "$Stage" "$SlotPath"');
  assert.ok(activate > probe && activate < installer.indexOf("CreateShortCut"));
  const firstLink = installer.indexOf("CreateShortCut");
  const register = installer.indexOf("WriteRegStr");
  assert.ok(probe > 0 && Math.min(firstLink, register) > probe);
  assert.match(installer.slice(probe, firstLink), /IfErrors/);
  assert.match(installer.slice(probe, firstLink), /Abort/);
  const activation = installer.slice(installer.indexOf("tryActivate:"), firstLink);
  assert.match(activation, /IntOp \$3 \$3 - 1/);
  assert.match(activation, /IfFileExists .* failed/);
  assert.match(activation, /IfErrors 0 activated/);
  assert.doesNotMatch(activation, /ExecWait/);
  assert.match(installer.slice(probe, firstLink), /StrCpy \$2 43/);
});

test("uninstaller removes app files only and leaves profiles and user projects alone", () => {
  const uninstall = installer.split('Section "Uninstall"')[1];
  assert.match(uninstall, /!include "\$\{OWNED_FILES\}"/);
  assert.match(uninstall, /RMDir "\$INSTDIR"/);
  assert.match(installer,/ReadRegStr \$0 HKCU "\$\{UNINSTALL_KEY\}" "InstallLocation"/);
  assert.doesNotMatch(uninstall, /APPDATA|MISAKA_HOME|PROFILE|DOCUMENTS|\.misaka/i);
  assert.doesNotMatch(uninstall, /RMDir \/r|\$Base\\/i);
});

test("a partial activation restores prior launchers and unfinished removal preserves registration",()=>{
  const uninstall=installer.split('Section "Uninstall"')[1]
  assert.ok(uninstall.indexOf("!include") < uninstall.indexOf("DeleteRegKey"))
  assert.match(uninstall.slice(0,uninstall.indexOf("DeleteRegKey")),/StrCmp \$RemovalFailed .* incomplete/)
  assert.match(uninstall,/incomplete:[\s\S]*SetErrorLevel 51[\s\S]*Abort/)
  assert.match(installer,/CreateShortCut [^\n]+\n  IfErrors linkFailed/)
  assert.match(installer,/WriteRegStr HKCU [^\n]+ "Current" [^\n]+\n  IfErrors registryFailed/)
  assert.match(installer,/linkFailed:[\s\S]*Rename .*previous-menu.*Misaka\.lnk/)
})

test("the Start menu CLI points to its own slot and rolls back with it", () => {
  const link = '"$SMPROGRAMS\\Misaka\\Misaka CLI ${APP_VERSION} ${SLOT}.lnk"';
  const target = '"$INSTDIR\\resources\\agent\\bin\\misaka.exe"';
  assert.ok(installer.includes("CreateShortCut " + link + " " + target));
  assert.ok(installer.includes("IfFileExists " + link + " registrationFailed"));
  const [install, remove] = installer.split('Section "Uninstall"');
  assert.ok(install.slice(install.indexOf("linkFailed:")).includes("Delete " + link));
  assert.ok(remove.includes("Delete " + link));
  assert.doesNotMatch(installer, /WriteReg(?:Str|ExpandStr).*"Path"/i);
});
