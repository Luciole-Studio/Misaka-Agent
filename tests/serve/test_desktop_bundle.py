"""The optional desktop runtime has a fail-closed build, independent of CLI releases."""

import os
import struct
import subprocess
import sys
from pathlib import Path

import pytest

from scripts import build_release as release


def test_bundle_includes_serve(tmp_path):
    # Execute the same import probe used with the staged interpreter in native CI.
    env = release.desktop_environment(tmp_path)
    release.probe_desktop(Path(sys.executable), release.project_version(), env)
    with pytest.raises(subprocess.CalledProcessError):
        release.probe_desktop(Path(sys.executable), "0.0.0", env)


def test_desktop_environment_contains_no_external_credentials(monkeypatch, tmp_path):
    for name in (
        "OPENAI_API_KEY",
        "ANTHROPIC_API_KEY",
        "GH_TOKEN",
        "CSC_LINK",
        "HTTPS_PROXY",
        "NODE_OPTIONS",
        "PYTHONPATH",
        "UV_INDEX_URL",
        "VITE_KEY",
        "STEP_5_API",
    ):
        monkeypatch.setenv(name, "secret-marker")
    env = release.desktop_environment(tmp_path)
    assert "secret-marker" not in str(env)
    assert Path(env["MISAKA_HOME"]).is_relative_to(tmp_path)
    assert Path(env["HOME"]).is_relative_to(tmp_path)
    assert env["MISAKA_OFFLINE"] == "1"
    assert env["CSC_IDENTITY_AUTO_DISCOVERY"] == "false"


@pytest.mark.parametrize("desktop", (False, True))
def test_frozen_extras_and_cli_fallback(monkeypatch, tmp_path, desktop):
    monkeypatch.setattr(release, "ROOT", tmp_path)
    monkeypatch.setattr(release, "_host_windows_arch", lambda: "x64")
    seen = []

    def failed_export(command, **kwargs):
        seen.append(command)
        return subprocess.CompletedProcess(command, 1, stdout="stale lock")

    monkeypatch.setattr(subprocess, "run", failed_export)
    monkeypatch.setattr(subprocess, "check_call", lambda cmd, **kw: seen.append(cmd))
    if desktop:
        with pytest.raises(SystemExit, match="lock"):
            release._install_project(Path("uv"), Path("python"), desktop=True)
        assert len(seen) == 1  # No unconstrained install after export failed.
    else:
        release._install_project(Path("uv"), Path("python"))
        assert seen[-1][-1] == ".[providers]"
    cmd = seen[0]
    assert cmd[1] == "export" and "--no-dev" in cmd and "--no-emit-project" in cmd
    assert ("--locked" if desktop else "--frozen") in cmd
    assert [cmd[i + 1] for i, arg in enumerate(cmd) if arg == "--extra"] == (
        ["providers", "serve"] if desktop else ["providers"]
    )


def test_locked_desktop_dependencies_require_hashes(monkeypatch, tmp_path):
    monkeypatch.setattr(release, "ROOT", tmp_path)
    monkeypatch.setattr(release, "_host_windows_arch", lambda: "x64")
    seen = []
    monkeypatch.setattr(
        subprocess, "run", lambda *a, **k: subprocess.CompletedProcess(a, 0)
    )
    monkeypatch.setattr(subprocess, "check_call", lambda cmd, **kw: seen.append(cmd))
    release._install_project(Path("uv"), Path("python"), desktop=True)
    assert "--require-hashes" in seen[0] and "-r" in seen[0]
    assert "--no-deps" in seen[1] and seen[1][-1] == os.fspath(tmp_path)


def test_native_target_is_checked_before_downloading(monkeypatch):
    monkeypatch.setattr(release, "host_target", lambda: "windows-arm64")
    monkeypatch.setattr(release, "_download", lambda *args: pytest.fail("download"))
    with pytest.raises(SystemExit, match="windows-x86_64"):
        release.main(["--desktop"])


@pytest.mark.parametrize("name", ("windows-x86_64", "darwin-arm64", "linux-x86_64"))
def test_each_supported_native_target_stages_without_a_cli_archive(
    tmp_path, monkeypatch, name
):
    monkeypatch.setattr(release, "ROOT", tmp_path)
    monkeypatch.setattr(release, "host_target", lambda: name)

    def stage(target, path, version, *, desktop):
        assert desktop and target == release.TARGETS[name]
        path.mkdir()
        (path / "test").write_text(version)

    monkeypatch.setattr(release, "_stage_runtime", stage)
    dest = release.build(name, desktop=True)
    assert (dest / "test").read_text() == release.project_version()
    with pytest.raises(SystemExit, match="machine"):
        release.build(
            "darwin-arm64" if name != "darwin-arm64" else "linux-x86_64", desktop=True
        )
    with pytest.raises(SystemExit, match="existing"):
        release.build(name, desktop=True)


def binary(platform):
    if platform == "win32":
        return b"MZ" + bytes(58) + b"\x40\0\0\0PE\0\0\x64\x86" + bytes(64)
    if platform == "linux":
        return b"\x7fELF\x02\x01\x01" + bytes(9) + struct.pack("<HH", 3, 62) + bytes(64)
    return struct.pack("<IIII", 0xFEEDFACF, 0x0100000C, 0, 2) + bytes(64)


@pytest.mark.parametrize(
    "name,platform,arch,python",
    [
        ("windows-x86_64", "win32", "x64", "python/python.exe"),
        ("linux-x86_64", "linux", "x64", "python/bin/python3"),
        ("darwin-arm64", "darwin", "arm64", "python/bin/python3"),
    ],
)
def test_native_runtime_layout_checks_interpreter_tools_and_dynamic_libraries(
    name, platform, arch, python, tmp_path, monkeypatch
):
    from types import SimpleNamespace

    from scripts import build_desktop as desktop

    # Synthetic headers are not Mach-O applications. Simulate only the
    # platform command here, and enforce codesign on actual payloads in CI.
    if platform == "darwin":
        monkeypatch.setattr(
            desktop, "subprocess", SimpleNamespace(run=lambda *a, **k: None)
        )
    target = desktop.versions()["targets"][name]
    assert (target["platform"], target["arch"], target["python"]) == (
        platform,
        arch,
        python,
    )
    ext = ".exe" if platform == "win32" else ""
    conda = "opt/conda/Library/bin" if ext else "opt/conda/bin"
    native = "python/DLLs/_sqlite3.pyd" if ext else "python/lib/extension.so"
    files = [
        python,
        native,
        *[f"tools/{tool}{ext}" for tool in release.BUNDLED_BINARIES],
        *[f"{conda}/{tool}{ext}" for tool in ("git", "pdftotext")],
    ]
    for relative in files:
        file = tmp_path / relative
        file.parent.mkdir(parents=True, exist_ok=True)
        file.write_bytes(binary(platform))
        file.chmod(0o755)
    with pytest.raises(ValueError, match="Missing native file misaka"):
        desktop.verify_native_runtime(tmp_path, target)
    cli = tmp_path / "bin" / ("misaka" + ext)
    cli.parent.mkdir()
    cli.write_bytes(binary(platform))
    cli.chmod(0o755)
    with pytest.raises(ValueError, match="Missing desktop CLI wrapper"):
        desktop.verify_native_runtime(tmp_path, target)
    wrapper = cli.with_name("misaka.wrap")
    interpreter = "../" + python
    standalone = release.cli_wrapper(interpreter, [], desktop=False)
    wrapper.write_text("\n".join(standalone) + "\n", encoding="utf-8")
    with pytest.raises(ValueError, match="Unexpected desktop CLI wrapper"):
        desktop.verify_native_runtime(tmp_path, target)
    bundled = release.cli_wrapper(interpreter, [], desktop=True)
    wrapper.write_text("\n".join(bundled) + "\n", encoding="utf-8")
    desktop.verify_native_runtime(tmp_path, target)
    for relative in (python, "bin/misaka" + ext, "tools/git" + ext, native, conda + "/pdftotext" + ext):
        file = tmp_path / relative
        file.write_bytes(binary("win32" if not ext else "linux"))
        with pytest.raises(ValueError, match="architecture"):
            desktop.verify_native_runtime(tmp_path, target)
        file.write_bytes(binary(platform))
    if os.name != "nt" and not ext:
        file.chmod(0o644)
        with pytest.raises(ValueError, match="executable"):
            desktop.verify_native_runtime(tmp_path, target)
        file.chmod(0o755)
    (tmp_path / f"tools/fd{ext}").unlink()
    with pytest.raises(ValueError, match="fd"):
        desktop.verify_native_runtime(tmp_path, target)


def test_linker_scripts_are_not_runtime_libraries(tmp_path):
    lib = tmp_path / "lib"
    lib.mkdir()
    linker = lib / "libgcc_s_asneeded.so"
    linker.write_text("/* GNU ld script */\nGROUP ( AS_NEEDED ( libgcc_s.so.1 ) -lgcc )\n")
    keep = {"libok.so": b"\x7fELF", "libbad.so": b"not an ELF file",
            "libbad2.so": b"GROUP ( \x00 )", "libbad.so.1": b"INPUT ( -lgcc )"}
    for name, data in keep.items():
        (lib / name).write_bytes(data)
    release._remove_linker_scripts(tmp_path)
    assert not linker.exists()
    for name, data in keep.items():
        assert (lib / name).read_bytes() == data


@pytest.mark.skipif(os.name == "nt", reason="POSIX conda staging")
def test_desktop_staging_flattens_only_private_runtime_links(tmp_path):
    stage = tmp_path / "stage"
    stage.mkdir()
    (stage / "python3.13").write_text("interpreter")
    (stage / "python3").symlink_to("python3.13")
    release.materialize_desktop_links(stage)
    assert not (stage / "python3").is_symlink()
    assert (stage / "python3").read_text() == "interpreter"
    (tmp_path / "outside").write_text("private")
    (stage / "python").symlink_to("../outside")
    with pytest.raises(ValueError, match="link"):
        release.materialize_desktop_links(stage)
