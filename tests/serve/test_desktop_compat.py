"""Cross-check the same payload and source fields the Electron host sees."""

import hashlib

import pytest


@pytest.fixture()
def bundle(tmp_path):
    from scripts import build_desktop as desktop

    resources = tmp_path / "中文 用户" / "resources"
    for name in ("agent/python/python.exe", "web/index.html"):
        file = resources / name
        file.parent.mkdir(parents=True)
        file.write_text(name)
    plan = desktop.Plan("0.19.31", "a" * 40, "0.1.0", "b" * 40)
    manifest = {
        "schema": 1,
        "platform": "win32",
        "arch": "x64",
        "signature": "unsigned-internal",
        "apiMajor": 1,
        "guiCommit": plan.gui_commit,
        "guiVersion": plan.gui_version,
        "agentCommit": plan.agent_commit,
        "agentVersion": plan.agent_version,
        "runtimeSha256": desktop.tree_sha256(resources / "agent"),
        "webSha256": desktop.tree_sha256(resources / "web"),
    }
    desktop.verify_bundle(resources, manifest, plan)
    return resources, manifest, plan


@pytest.mark.parametrize("relative", ["agent/python/python.exe", "web/index.html"])
def test_bad_digest_refuses_start(bundle, relative):
    from scripts import build_desktop as desktop

    resources, manifest, plan = bundle
    (resources / relative).write_bytes(b"modified")
    with pytest.raises(ValueError, match="digest"):
        desktop.verify_bundle(resources, manifest, plan)


@pytest.mark.parametrize(
    "field,wrong",
    [
        ("agentCommit", "a" * 39),
        ("guiCommit", "c" * 40),
        ("guiVersion", "1.0.0"),
        ("agentVersion", "0.19.30"),
        ("apiMajor", 2),
        ("apiMajor", True),
        ("arch", "arm64"),
        ("platform", "linux"),
        ("signature", "signed"),
    ],
)
def test_unsupported_pair_or_false_signature(bundle, field, wrong):
    from scripts import build_desktop as desktop

    resources, manifest, plan = bundle
    with pytest.raises(ValueError):
        desktop.verify_bundle(resources, {**manifest, field: wrong}, plan)


def test_digest_is_sorted_per_directory_in_javascript_utf16_order(tmp_path):
    from scripts import build_desktop as desktop

    expected = hashlib.sha256()
    names = ["a/📁.txt", "a/\ue000", "a.txt", "中.txt"]
    for name in reversed(names):
        file = tmp_path / name
        file.parent.mkdir(exist_ok=True)
        file.write_bytes(b"0")
    for name in names:
        expected.update(name.encode("utf-8") + b"\0" + hashlib.sha256(b"0").digest())
    assert desktop.tree_sha256(tmp_path) == expected.hexdigest()


def test_refuse_links_and_private_config(tmp_path):
    from scripts import build_desktop as desktop

    secret = tmp_path / ".env.local"
    secret.write_bytes(b"never-include-this")
    with pytest.raises(ValueError, match="private"):
        desktop.tree_sha256(tmp_path)
    secret.rename(tmp_path / "ordinary-file")
    (tmp_path / "link").symlink_to(tmp_path / "ordinary-file")
    with pytest.raises(ValueError, match="link"):
        desktop.tree_sha256(tmp_path)


def test_embedded_manifest_is_the_named_file_not_a_substring(tmp_path):
    import json
    import struct

    from scripts import build_desktop as desktop

    asar = tmp_path / "app.asar"
    payload = b'{"schema":1}'
    entry = {"size": len(payload), "offset": "0"}
    header = json.dumps({"files": {"dist": {"files": {"bundle.json": entry}}}}).encode()
    padded = header + bytes((-len(header)) % 4)
    prefix = struct.pack("<IIII", 4, len(padded) + 8, len(padded) + 4, len(header))
    asar.write_bytes(prefix + padded + payload + b"another file")
    assert desktop.embedded_manifest(asar) == payload
    asar.write_bytes(prefix + padded.replace(b"bundle.json", b"unused.json") + payload)
    with pytest.raises(ValueError):
        desktop.embedded_manifest(asar)


def test_source_drift_rejected_outside_the_serve_package(tmp_path, monkeypatch):
    from scripts import build_desktop as desktop

    src = tmp_path / "agent"
    dst = tmp_path / "runtime"
    for directory in (src, dst):
        (directory / "misaka/core").mkdir(parents=True)
        (directory / "misaka/core/worker.py").write_text("# current")
    (src / "pyproject.toml").write_text(
        '[tool.hatch.build.targets.wheel]\nexclude=["misaka/excluded"]\n'
    )
    (src / "misaka/excluded").mkdir()
    (src / "misaka/excluded/test.py").write_text("# never shipped")
    monkeypatch.setattr(desktop, "ROOT", src)
    desktop.verify_modules(dst)
    (dst / "misaka/core/worker.py").write_text("# old")
    with pytest.raises(ValueError, match="worker.py"):
        desktop.verify_modules(dst)


def test_tag_alone_cannot_enable_a_local_only_gui(monkeypatch):
    from scripts import build_desktop as desktop

    cfg = desktop.versions()
    monkeypatch.setattr(
        desktop, "versions", lambda: {**cfg, "gui_commit": None, "gui_repository": None}
    )
    with pytest.raises(SystemExit, match="GUI"):
        desktop.main(["--verify-only", "--tag", "v" + cfg["agent_version"]])
