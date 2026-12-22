"""The desktop dry run never modifies existing release assets."""

import json
import struct
from pathlib import Path
from types import SimpleNamespace

import jsonschema
import pytest

from scripts import build_release as release

ROOT = Path(__file__).resolve().parents[2]


@pytest.mark.parametrize("stable", [False, True])
def test_desktop_release_tag_matches_channel_and_version(stable):
    from scripts import build_desktop as desktop

    version = desktop.versions()["desktop_version"]
    pilot, release_tag = "desktop-pilot-v" + version, "desktop-v" + version
    expected, other = (release_tag, pilot) if stable else (pilot, release_tag)
    desktop.check_tag(expected, version, distribution=stable)
    for wrong in (version, "v" + version, other, expected + "-rc1", "main", "../" + expected):
        with pytest.raises(ValueError, match="tag"):
            desktop.check_tag(wrong, version, distribution=stable)


def test_cli_publication_ignores_desktop_prereleases():
    workflow = (ROOT / ".github/workflows/release.yml").read_text()
    assert workflow.count("startsWith(github.event.release.tag_name, 'v')") == 2
    rehearsal = (ROOT / ".github/workflows/desktop-release.yml").read_text()
    assert "desktop-pilot-vX.Y.Z" in rehearsal


def test_asset_names_disjoint():
    from scripts import build_desktop as desktop

    version = release.project_version()
    cli_assets = {release._archive_filename(version, name) for name in release.TARGETS}
    cli_assets.update(release.render_winget(version, release.placeholder_hashes()))
    cli_assets.update(["SHA256SUMS", "misaka.rb", "NOTES.md"])
    names = desktop.asset_names(version)
    assert set(names) == {
        f"Misaka-Desktop-{version}-windows-x64-Setup.exe",
        "desktop-manifest.json",
        "Desktop-SHA256SUMS",
    }
    assert cli_assets.isdisjoint(names)
    desktop.check_available(version, cli_assets)
    with pytest.raises(ValueError):
        desktop.asset_names("1/../2")


def test_desktop_assets_are_disjoint_by_platform_and_do_not_accept_the_wrong_architecture():
    from scripts import build_desktop as desktop

    all_names = set()
    expected = {
        "windows-x86_64": {"exe"},
        "linux-x86_64": {"deb", "AppImage"},
        "darwin-arm64": {"dmg"},
    }
    assert set(desktop.versions()["targets"]) == expected.keys()
    for key, extensions in expected.items():
        names = desktop.asset_names("1.2.3", key)
        assert all_names.isdisjoint(names)
        assert {Path(name).suffix[1:] for name in names[:-2]} == extensions
        all_names.update(names)
        for name in names:
            with pytest.raises(ValueError, match="already exists"):
                desktop.check_available("1.2.3", [name.upper()], key)
    for key in ["darwin-x86_64", "linux-arm64", "windows-arm64"]:
        with pytest.raises(ValueError):
            desktop.asset_names("1.2.3", key)
    assert all(
        release.TARGETS[key].runner
        in (ROOT / ".github/workflows/desktop-release.yml").read_text()
        for key in expected
    )


def test_existing_asset_never_overwritten(tmp_path):
    from scripts import build_desktop as desktop

    version = release.project_version()
    for name in desktop.asset_names(version):
        with pytest.raises(ValueError, match="already exists"):
            desktop.check_available(version, ["SHA256SUMS", name.upper()])
    sentinel = tmp_path / "Desktop-SHA256SUMS"
    sentinel.write_bytes(b"old")
    plan = desktop.Plan(version, "a" * 40, "0.1.0", "b" * 40)
    with pytest.raises(ValueError, match="already exists"):
        desktop.collect(tmp_path, plan)
    assert sentinel.read_bytes() == b"old"
    assert not (tmp_path / "desktop-manifest.json").exists()


@pytest.mark.parametrize("pin", [None, "main", "a" * 39, "0" * 40, "b" * 40])
def test_gui_drift_and_unpinned_release_refused(pin):
    from scripts import build_desktop as desktop

    with pytest.raises(ValueError, match="GUI"):
        desktop.check_gui_commit(pin, "a" * 40, require_pin=True)


def test_local_check_is_read_only_and_checks_gui_and_protocol(tmp_path, monkeypatch):
    from scripts import build_desktop as desktop

    monkeypatch.chdir(tmp_path)
    assert desktop.main(["--verify-only"]) == 0
    assert list(tmp_path.iterdir()) == []
    assert desktop.check_gui_commit(None, "a" * 40, require_pin=False) is None
    with pytest.raises(ValueError, match="GUI"):
        desktop.check_gui_commit("b" * 40, "a" * 40, require_pin=False)
    with pytest.raises(ValueError, match="GUI"):
        desktop.check_gui_commit("0" * 40, "0" * 40, require_pin=True)
    with pytest.raises(SystemExit):
        desktop.main(["--verify-only", "--gui-dir", str(tmp_path)])


def test_monorepo_gui_uses_one_commit_and_one_contract(monkeypatch):
    from scripts import build_desktop as desktop

    # A release source archive need not include .git. Only check revision identity in a checkout.
    if not (ROOT / ".git").exists():
        pytest.skip("Source archive without Git metadata")
    gui = ROOT / "gui"
    cfg = desktop.versions()
    plan = desktop.resolve_plan(cfg, gui, clean=False)
    assert plan.agent_commit == plan.gui_commit == desktop.git(ROOT, "rev-parse", "HEAD")
    assert not (gui / "packages/client/contracts/v1/schema.json").exists()
    assert all((ROOT / "contracts/gui/v1" / name).is_file() for name in ("schema.json", "examples.json"))

    real = desktop.git
    def drift(directory, *args):
        if directory == gui and args == ("rev-parse", "HEAD"):
            return "d" * 40 if plan.agent_commit != "d" * 40 else "e" * 40
        return real(directory, *args)

    monkeypatch.setattr(desktop, "git", drift)
    with pytest.raises(ValueError, match="must match Agent commit"):
        desktop.resolve_plan(cfg, gui, clean=False)


def test_monorepo_rejects_untracked_inputs_and_redirected_gui(monkeypatch):
    from scripts import build_desktop as desktop

    if not (ROOT / ".git").exists():
        pytest.skip("Source archive without Git metadata")
    real = desktop.git
    def incomplete(directory, *args):
        return "" if args[0] == "ls-files" else real(directory, *args)

    cfg = desktop.versions()
    gui = ROOT / "gui"
    monkeypatch.setattr(desktop, "git", incomplete)
    with pytest.raises(ValueError, match="tracked"):
        desktop.resolve_plan(cfg, gui, clean=False)
    monkeypatch.setattr(desktop, "_is_link", lambda path: path == gui)
    with pytest.raises(ValueError, match="linked GUI"):
        desktop.resolve_plan(cfg, gui, clean=False)


def test_unsigned_assets_never_pass_a_release_check():
    from scripts import build_desktop as desktop

    with pytest.raises(SystemExit, match="unsigned"):
        desktop.main(["--verify-only", "--require-signed"])


def test_collected_assets_are_verifiable_and_tamper_evident(tmp_path, monkeypatch):
    from scripts import build_desktop as desktop

    version = release.project_version()
    plan = desktop.Plan(version, "a" * 40, "0.1.0", "b" * 40)
    setup, manifest, sums = desktop.asset_names(version)
    (tmp_path / setup).write_bytes(b"MZ" + bytes(58) + b"\x40\0\0\0PE\0\0\x4c\x01")
    (tmp_path / "SHA256SUMS").write_bytes(b"cli")
    # Detailed file validation is covered in test_desktop_compat and native packaging.
    bundle = {
        "schema": 1,
        "platform": "win32",
        "arch": "x64",
        "apiMajor": 1,
        "guiVersion": plan.gui_version,
        "guiCommit": plan.gui_commit,
        "agentVersion": version,
        "agentCommit": plan.agent_commit,
        "runtimeSha256": "c" * 64,
        "webSha256": "d" * 64,
        "signature": "unsigned-internal",
    }
    (tmp_path / "bundle.json").write_text(json.dumps(bundle))
    monkeypatch.setattr(desktop, "verify_payload", lambda *args: bundle)
    unpacked = tmp_path / "win-unpacked"
    (unpacked / "resources").mkdir(parents=True)
    for file in ("resources/app.asar", *desktop.LICENSE_FILES):
        (unpacked / file).parent.mkdir(parents=True, exist_ok=True)
        (unpacked / file).write_text("data")
    desktop.collect(tmp_path, plan)
    obj = json.loads((tmp_path / manifest).read_text())
    schema = json.loads((ROOT / "release/desktop/manifest.schema.json").read_text())
    jsonschema.Draft202012Validator.check_schema(schema)
    jsonschema.validate(instance=obj, schema=schema)
    assert obj["installer"]["sha256"] == release._sha256(tmp_path / setup)
    assert obj["signature"] == "unsigned-internal"
    assert str(tmp_path) not in json.dumps(obj)
    assert (tmp_path / "SHA256SUMS").read_bytes() == b"cli"
    before = (tmp_path / sums).read_bytes()
    desktop.collect(tmp_path, plan, verify_only=True)
    assert (tmp_path / sums).read_bytes() == before
    with pytest.raises(ValueError, match="already exists"):
        desktop.collect(tmp_path, plan)
    for name in (setup, manifest, sums, "win-unpacked/resources/app.asar"):
        old = (tmp_path / name).read_bytes()
        (tmp_path / name).write_bytes(old + b"modified")
        with pytest.raises(ValueError):
            desktop.collect(tmp_path, plan, verify_only=True)
        (tmp_path / name).write_bytes(old)


def test_ci_dry_runs_have_no_publish_or_signing_credentials():
    for filename in ("desktop-check.yml", "desktop-release.yml"):
        workflow = (ROOT / ".github/workflows" / filename).read_text()
        assert "contents: read" in workflow and "contents: write" not in workflow
        assert "persist-credentials: false" in workflow
        assert "gh release upload" not in workflow
        assert "secrets." not in workflow and "--clobber" not in workflow
        assert "--verify-only" in workflow


@pytest.mark.parametrize("key", ("linux-x86_64", "darwin-arm64"))
def test_native_sidecar_checks_all_formats_and_the_embedded_source_pair(
    tmp_path, monkeypatch, key
):
    from scripts import build_desktop as desktop

    plan = desktop.Plan(release.project_version(), "a" * 40, "0.3.0", "b" * 40, key)
    target = desktop.versions()["targets"][key]
    mac = target["platform"] == "darwin"
    unpacked = tmp_path / target["unpacked"]
    resources = unpacked / target["resources"]
    binary = (
        struct.pack("<IIII", 0xFEEDFACF, 0x0100000C, 0, 2) + bytes(64)
        if mac
        else b"\x7fELF\x02\x01\x01\0AI\x02"
        + bytes(5)
        + struct.pack("<HH", 3, 62)
        + bytes(64)
    )

    def write(path, data):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)
        path.chmod(0o755)

    write(unpacked / target["executable"], binary)
    write(resources / "web/index.html", b"html")
    write(resources / "agent" / target["python"], binary)
    for license_name in desktop.LICENSE_FILES:
        root = resources if mac or license_name.startswith("resources/") else unpacked
        write(root / license_name.removeprefix("resources/"), b"notice")
    data = {
        "schema": 2,
        "apiMajor": 1,
        **{k: target[k] for k in ("python", "tools", "platform", "arch", "signature")},
        "agentCommit": plan.agent_commit,
        "agentVersion": plan.agent_version,
        "guiCommit": plan.gui_commit,
        "guiVersion": plan.gui_version,
        "runtimeSha256": desktop.tree_sha256(resources / "agent"),
        "webSha256": desktop.tree_sha256(resources / "web"),
    }
    blob = json.dumps(data).encode()
    write(tmp_path / "bundle.json", blob)
    entry = {"size": len(blob), "offset": "0"}
    header = json.dumps({"files": {"dist": {"files": {"bundle.json": entry}}}}).encode()
    padded = header + bytes((-len(header)) % 4)
    prefix = struct.pack("<IIII", 4, len(padded) + 8, len(padded) + 4, len(header))
    write(resources / "app.asar", prefix + padded + blob)
    *packages, manifest, checks = desktop.asset_names(plan.agent_version, key)
    for filename in packages:
        write(tmp_path / filename, binary)
    # Native packaging commands and Python installations are verified on the
    # matching runners. Here the ASAR, hashes and files are read for real.
    calls = []
    monkeypatch.setattr(desktop, "sys", SimpleNamespace(platform=target["platform"]))
    monkeypatch.setattr(desktop, "verify_runtime", lambda *args: calls.append(args))
    monkeypatch.setattr(
        desktop,
        "subprocess",
        SimpleNamespace(
            check_output=lambda *args, **kw: "amd64",
            run=lambda cmd, **kw: calls.append(cmd),
        ),
    )
    desktop.collect(tmp_path, plan)
    assert (resources / "agent", plan.agent_version, key) in calls
    if mac:
        assert any("--deep" in call for call in calls)
    desktop.collect(tmp_path, plan, verify_only=True)
    obj = json.loads((tmp_path / manifest).read_text())
    schema = json.loads((ROOT / "release/desktop/manifest.schema.json").read_text())
    jsonschema.validate(obj, schema)
    for field, invalid in [
        ("arch", "x64" if mac else "arm64"),
        ("signature", "signed"),
        ("python", "override"),
    ]:
        assert not jsonschema.Draft202012Validator(schema).is_valid(
            {**obj, field: invalid}
        )
    assert len((tmp_path / checks).read_text().splitlines()) == 1 + len(packages)
    for filename in packages:
        write(tmp_path / filename, binary + b"changed")
        with pytest.raises(ValueError):
            desktop.collect(tmp_path, plan, verify_only=True)
        write(tmp_path / filename, binary)
    write(resources / "web/index.html", b"changed")
    with pytest.raises(ValueError, match="digest"):
        desktop.collect(tmp_path, plan, verify_only=True)


@pytest.mark.parametrize("target", ["windows-x86_64", "linux-x86_64", "darwin-arm64"])
def test_desktop_cli_is_isolated_and_uses_the_sealed_interpreter(tmp_path, target):
    from scripts import build_desktop as desktop

    layout = desktop.versions()["targets"][target]
    path = tmp_path / "bin" / "misaka.wrap"
    path.parent.mkdir()
    lines = release.cli_wrapper("../" + layout["python"], [], desktop=True)
    path.write_text("\n".join(lines), encoding="utf8")
    desktop.verify_cli_wrapper(tmp_path, layout)
    assert all(arg in lines for arg in ("arg=-I", "arg=-B", "env=PYTHONDONTWRITEBYTECODE=1"))
    assert release.cli_wrapper("python", [], desktop=False)[1:3] == ["arg=-m", "arg=misaka"]
    for bad in (lines[1:], [s for s in lines if s != "arg=-B"], [*lines, "arg=serve"],
                [*lines, "exec=../other"], [*lines, "env=PYTHONDONTWRITEBYTECODE=0"]):
        path.write_text("\n".join(bad), encoding="utf8")
        with pytest.raises(ValueError, match="CLI"):
            desktop.verify_cli_wrapper(tmp_path, layout)
