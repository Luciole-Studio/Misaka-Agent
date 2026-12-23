"""Build or audit a native desktop candidate. Release builds use named OS signing identities."""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import shutil
import struct
import subprocess
import sys
import tempfile
import tomllib
from dataclasses import dataclass
from pathlib import Path

if __package__:
    from . import build_release as release
else:
    import build_release as release

ROOT = Path(__file__).resolve().parents[1]
SPECS = ROOT / "release" / "desktop"
WINDOWS = "windows-x86_64"
LICENSE_FILES = (
    "LICENSE.electron.txt",
    "LICENSES.chromium.html",
    "resources/agent/LICENSE",
    "resources/agent/NOTICE",
    "resources/agent/THIRD_PARTY_NOTICES.md",
    "resources/agent/BUNDLED.txt",
    "resources/agent/python/LICENSE.txt",
    "resources/notices/LICENSE",
    "resources/notices/NOTICE",
    "resources/notices/THIRD_PARTY_NOTICES.md",
    "resources/notices/provenance.md",
)


def read_json(path: Path) -> dict:
    obj = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(obj, dict):
        raise TypeError(f"Invalid {path.name}")
    return obj


def check_version(version: str) -> None:
    if not isinstance(version, str) or not re.fullmatch(
        r"[0-9]+\.[0-9]+\.[0-9]+", version
    ):
        raise ValueError("Expected a numeric three-component version.")


def check_tag(tag: str, version: str, *, distribution: bool) -> None:
    prefix = "desktop-v" if distribution else "desktop-pilot-v"
    if tag != f"{prefix}{version}":
        raise ValueError(f"Expected desktop tag {prefix}{version} for this channel.")


def check_commit(commit: str, name: str) -> None:
    if (
        not isinstance(commit, str)
        or not re.fullmatch("[0-9a-f]{40}", commit)
        or commit == "0" * 40
    ):
        raise ValueError(f"{name} requires a full Git commit.")


def check_gui_commit(pin: str | None, actual: str, *, require_pin: bool) -> None:
    check_commit(actual, "GUI")
    if pin is None and not require_pin:
        return
    check_commit(pin, "GUI")
    if pin != actual:
        raise ValueError("GUI commit drift.")


def asset_names(version: str, target: str = WINDOWS) -> tuple[str, ...]:
    check_version(version)
    if target not in release.DESKTOP_TARGETS:
        raise ValueError("Unsupported desktop target.")
    if target == WINDOWS:
        return (
            f"Misaka-Desktop-{version}-windows-x64-Setup.exe",
            "desktop-manifest.json",
            "Desktop-SHA256SUMS",
        )
    suffix = "macos-arm64" if target == "darwin-arm64" else "linux-x64"
    formats = versions()["targets"][target]["formats"]
    return (
        *[f"Misaka-Desktop-{version}-{suffix}.{ext}" for ext in formats],
        f"desktop-manifest-{suffix}.json",
        f"Desktop-SHA256SUMS-{suffix}",
    )


def check_available(
    version: str, current: list[str] | set[str], target: str = WINDOWS
) -> None:
    taken = {name.casefold() for name in current}
    for name in asset_names(version, target):
        if name.casefold() in taken:
            raise ValueError(f"{name} already exists. No assets were replaced.")


def versions() -> dict:
    config = read_json(SPECS / "versions.json")
    for key in (
        "agent_version",
        "gui_version",
        "desktop_version",
        "node",
        "pnpm",
        "electron",
        "electron-builder",
    ):
        check_version(config[key])
    if config["desktop_version"] != config["gui_version"]:
        raise ValueError("The desktop version must track the GUI, independently of the Agent.")
    if config["agent_version"] != release.project_version():
        raise ValueError("Agent version mismatch in versions.json.")
    if set(config["targets"]) != set(release.DESKTOP_TARGETS):
        raise ValueError("Desktop targets do not match the release matrix.")
    for key, target in config["targets"].items():
        os_name, arch = key.split("-")
        if (
            key not in release.TARGETS
            or target["platform"] != ("win32" if os_name == "windows" else os_name)
            or target["arch"] != ("x64" if arch == "x86_64" else arch)
            or target["python"]
            != ("python/python.exe" if key == WINDOWS else "python/bin/python3")
            or target["tools"] != "tools"
            or target["signature"]
            != ("adhoc-internal" if os_name == "darwin" else "unsigned-internal")
            or target["formats"]
            != {
                "windows": ["Setup.exe"],
                "linux": ["deb", "AppImage"],
                "darwin": ["dmg"],
            }[os_name]
        ):
            raise ValueError("Incompatible desktop target layout.")
        for field in ("unpacked", "executable", "resources"):
            path = target[field]
            if not re.fullmatch(r"[A-Za-z0-9./_-]+", path) or any(
                p in ("", ".", "..") for p in path.split("/")
            ):
                raise ValueError("Invalid desktop layout path.")
    contract = read_json(ROOT / "contracts/gui/v1/examples.json")
    if (
        type(config["api_major"]) is not int
        or config["api_major"] != 1
        or 1 not in contract["hello"]["apiMajors"]
    ):
        raise ValueError("Unsupported API major.")
    pin, repository = config["gui_commit"], config["gui_repository"]
    if pin is not None or repository is not None:
        check_commit(pin, "GUI")
        if repository not in {"Luciole-Studio/Misaka-GUI", "AlexenderSokolov/Misaka-Desktop-Pilot"}:
            raise ValueError("Unrecognized GUI repository.")
    return config


def git(directory: Path, *args: str) -> str:
    return subprocess.check_output(
        ["git", "-C", str(directory), "--no-optional-locks", *args],
        env=release.desktop_environment(directory),
        text=True,
        encoding="utf-8",
        stderr=subprocess.DEVNULL,
    ).strip()


@dataclass(frozen=True)
class Plan:
    agent_version: str
    agent_commit: str
    gui_version: str
    gui_commit: str
    target: str = WINDOWS
    desktop_version: str | None = None
    distribution: bool = False

    @property
    def app_version(self) -> str:
        # Historical sidecars used the Agent version as the application version.
        return self.desktop_version or self.agent_version

    @property
    def signature(self) -> str:
        if self.distribution:
            return {
                "windows-x86_64": "authenticode",
                "darwin-arm64": "developer-id-notarized",
                "linux-x86_64": "ed25519-manifest",
            }[self.target]
        return versions()["targets"][self.target]["signature"]

    def __post_init__(self):
        check_version(self.app_version)
        check_version(self.agent_version)
        check_version(self.gui_version)
        check_commit(self.agent_commit, "Agent")
        check_commit(self.gui_commit, "GUI")
        if self.target not in release.DESKTOP_TARGETS:
            raise ValueError("Unsupported desktop target.")


def _is_link(path: Path) -> bool:
    return path.is_symlink() or path.is_junction()


def _check_no_link_under_root(path: Path) -> None:
    raw = Path(os.path.abspath(path))
    if _is_link(raw):
        raise ValueError("Refusing a linked GUI directory.")
    for base in (Path(os.path.abspath(ROOT)), ROOT.resolve()):
        if raw.is_relative_to(base):
            current = base
            for part in raw.relative_to(base).parts:
                current = current / part
                if _is_link(current):
                    raise ValueError("Refusing a linked GUI directory.")


def is_nested_gui(gui: Path) -> bool:
    return gui.resolve().is_relative_to(ROOT.resolve())


def resolve_plan(
    config: dict, gui: Path, *, clean: bool, target: str = WINDOWS, distribution: bool = False
) -> Plan:
    _check_no_link_under_root(gui)
    root_resolved = ROOT.resolve()
    gui_resolved = gui.resolve()
    nested = gui_resolved.is_relative_to(root_resolved)
    if nested and gui_resolved != root_resolved / "gui":
        raise ValueError("The nested GUI must live at ROOT/gui.")
    desktop = gui_resolved / "apps" / "desktop"
    if nested:
        for path in (
            gui_resolved / "apps",
            desktop,
            gui_resolved / "apps" / "web",
            gui_resolved / "packages",
            gui_resolved / "packages" / "client",
        ):
            if _is_link(path):
                raise ValueError("Refusing a linked directory inside the nested GUI.")
    for directory in (gui_resolved, desktop):
        if read_json(directory / "package.json")["version"] != config["gui_version"]:
            raise ValueError("GUI package version mismatch.")
        if any(directory.glob(".env*")) or (directory / ".npmrc").exists():
            raise ValueError("Use a clean GUI checkout without local credentials.")
    if any((gui_resolved / "apps/web").glob(".env*")):
        raise ValueError("Refusing a web build with local environment overrides.")
    locks = read_json(desktop / "package-lock.json")["packages"]
    deps = read_json(desktop / "package.json")["devDependencies"]
    for tool in ("electron", "electron-builder"):
        if (
            deps[tool] != config[tool]
            or locks["node_modules/" + tool]["version"] != config[tool]
        ):
            raise ValueError(f"{tool} version mismatch.")
    if nested:
        gui_contracts = gui_resolved / "packages/client/contracts/v1"
        if gui_contracts.exists() or _is_link(gui_contracts):
            raise ValueError(
                "Nested GUI must not contain separate contract copies; use root contracts/gui/v1."
            )
        for file in ("schema.json", "examples.json"):
            read_json(ROOT / "contracts/gui/v1" / file)
    else:
        for file in ("schema.json", "examples.json"):
            if read_json(gui_resolved / "packages/client/contracts/v1" / file) != read_json(
                ROOT / "contracts/gui/v1" / file
            ):
                raise ValueError("GUI contract drift.")
    if not (gui_resolved / "pnpm-lock.yaml").is_file():
        raise ValueError("The GUI lockfile is required.")
    if not (ROOT / ".git").exists():
        raise ValueError("Agent source requires a Git checkout.")
    agent_top = Path(git(ROOT, "rev-parse", "--show-toplevel")).resolve()
    if agent_top != root_resolved:
        raise ValueError("Agent checkout root does not match repository top level.")
    if nested:
        if (gui_resolved / ".git").exists() or _is_link(gui_resolved / ".git"):
            raise ValueError("Nested GUI must not contain its own Git checkout.")
        gui_top = Path(git(gui_resolved, "rev-parse", "--show-toplevel")).resolve()
        if gui_top != agent_top:
            raise ValueError(
                "Nested GUI must belong to the same Git repository as Agent."
            )
        required_tracked = {
            "gui/package.json",
            "gui/pnpm-lock.yaml",
            "contracts/gui/v1/schema.json",
            "contracts/gui/v1/examples.json",
            "gui/packages/client/src/generated.ts",
            "gui/apps/desktop/package.json",
            "gui/apps/desktop/package-lock.json",
        }
        tracked = set(
            git(ROOT, "ls-files", "--", *sorted(required_tracked)).splitlines()
        )
        if tracked != required_tracked:
            raise ValueError(
                "Nested GUI source files must be tracked by the monorepo Git repository."
            )
        if clean and git(ROOT, "status", "--porcelain", "--untracked-files=normal"):
            raise ValueError(f"Commit local changes before building {ROOT.name}.")
    else:
        if not (gui_resolved / ".git").exists():
            raise ValueError("Each source requires its own Git checkout.")
        gui_top = Path(git(gui_resolved, "rev-parse", "--show-toplevel")).resolve()
        if gui_top != gui_resolved:
            raise ValueError("Separate GUI checkout must be a Git repository top level.")
        for source in (ROOT, gui_resolved):
            if clean and git(source, "status", "--porcelain", "--untracked-files=normal"):
                raise ValueError(f"Commit local changes before building {source.name}.")
    agent_commit = git(ROOT, "rev-parse", "HEAD")
    gui_commit = git(gui_resolved, "rev-parse", "HEAD")
    if nested and gui_commit != agent_commit:
        raise ValueError("Monorepo GUI commit must match Agent commit.")
    plan = Plan(
        config["agent_version"],
        agent_commit,
        config["gui_version"],
        gui_commit,
        target,
        config["desktop_version"],
        distribution,
    )
    check_gui_commit(config["gui_commit"], plan.gui_commit, require_pin=False)
    return plan


def tree_sha256(root: Path) -> str:
    """Match apps/desktop/src/bundle.ts including recursive UTF-16 filename order."""
    digest = hashlib.sha256()

    def visit(folder: Path) -> None:
        if folder.is_symlink() or folder.is_junction() or not folder.is_dir():
            raise ValueError("Refusing a linked or missing directory.")
        for file in sorted(
            folder.iterdir(), key=lambda entry: entry.name.encode("utf-16-be")
        ):
            name = file.name.casefold()
            if (
                name.startswith(".env")
                or name
                in {
                    ".git",
                    ".misaka",
                    ".npmrc",
                    "auth.json",
                    ".netrc",
                    ".ssh",
                    ".aws",
                    "id_rsa",
                    "id_ed25519",
                    "mcp-auth.json",
                    "workspaces.db",
                    "misakahome",
                    "desktop-profile",
                    "settings.json",
                    "models.json",
                    "secrets.json",
                }
                or (
                    folder == root
                    and name in {"credentials", "state", "logs", "userdata"}
                )
            ):
                raise ValueError("Refusing private configuration in a bundle.")
            if file.is_symlink() or file.is_junction():
                raise ValueError("Refusing a link in a bundle.")
            if file.is_dir():
                visit(file)
            elif file.is_file():
                digest.update(file.relative_to(root).as_posix().encode("utf-8"))
                digest.update(b"\x00")
                digest.update(bytes.fromhex(release._sha256(file)))
            else:
                raise ValueError("Refusing a non-regular file in a bundle.")

    visit(root)
    return digest.hexdigest()


def verify_bundle(resources: Path, manifest: dict, plan: Plan) -> None:
    target = versions()["targets"][plan.target]
    expected = {
        "schema": 2,
        **{
            key: target[key]
            for key in ("platform", "arch", "signature", "python", "tools")
        },
        "apiMajor": 1,
        "signature": plan.signature,
        "guiCommit": plan.gui_commit,
        "guiVersion": plan.gui_version,
        "agentCommit": plan.agent_commit,
        "agentVersion": plan.agent_version,
    }
    # Historical Windows sidecars used an implicit interpreter and tools path.
    if plan.target == WINDOWS and manifest.get("schema") == 1:
        expected["schema"] = 1
        del expected["python"], expected["tools"]
    if any(
        type(manifest.get(k)) is not type(v) or manifest[k] != v
        for k, v in expected.items()
    ):
        raise ValueError(
            "Incompatible desktop platform, source, API or signature status."
        )
    if (
        not (resources / "web/index.html").is_file()
        or not (resources / "agent" / target["python"]).is_file()
    ):
        raise ValueError("Missing runtime or UI.")
    expected["runtimeSha256"] = tree_sha256(resources / "agent")
    expected["webSha256"] = tree_sha256(resources / "web")
    if manifest != expected:
        raise ValueError("Invalid desktop bundle digest or unexpected fields.")


def verify_modules(packages: Path) -> None:
    """Refuse a stale Python overlay even when the product version is unchanged."""
    metadata = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    excludes = metadata["tool"]["hatch"]["build"]["targets"]["wheel"]["exclude"]
    excluded_dirs = tuple(item.rstrip("/") + "/" for item in excludes)
    source = {
        path.relative_to(ROOT)
        for path in (ROOT / "misaka").rglob("*.py")
        if not path.relative_to(ROOT).as_posix().startswith(excluded_dirs)
    }
    installed = {
        path.relative_to(packages) for path in (packages / "misaka").rglob("*.py")
    }
    if not source or installed != source:
        raise ValueError(
            "The runtime's Misaka modules differ from the source checkout."
        )
    for file in source:
        if (ROOT / file).read_bytes() != (packages / file).read_bytes():
            raise ValueError(f"Runtime differs from source in {file.name}.")


def _native_binary(file: Path, platform: str, *, executable: bool = True) -> None:
    if file.is_symlink() or not file.is_file():
        raise ValueError(f"Missing native file {file.name}.")
    if (
        executable
        and platform != "win32"
        and os.name != "nt"
        and not file.stat().st_mode & 0o111
    ):
        raise ValueError(f"File is not executable: {file.name}.")
    with file.open("rb") as stream:
        data = stream.read(64)
        if platform == "win32":
            ok = release._pe_machine(file) == 0x8664
        elif platform == "linux":
            ok = (
                len(data) == 64
                and data[:6] == b"\x7fELF\x02\x01"
                and data[16:18] in (b"\x02\0", b"\x03\0")
                and data[18:20] == b"\x3e\0"
            )
        else:
            ok = (
                len(data) == 64
                and data[:8] == b"\xcf\xfa\xed\xfe\x0c\0\0\x01"
                and (not executable or data[12:16] == b"\x02\0\0\0")
            )
            # Universal Python extension wheels must actually include a native slice.
            if not executable and data[:4] in (
                b"\xca\xfe\xba\xbe",
                b"\xca\xfe\xba\xbf",
            ):
                count = int.from_bytes(data[4:8], "big")
                size = 20 if data[3] == 0xBE else 32
                if 1 <= count <= 16:
                    stream.seek(8)
                    for _ in range(count):
                        record = stream.read(size)
                        if len(record) == size and record[:4] == b"\x01\0\0\x0c":
                            stream.seek(
                                int.from_bytes(
                                    record[8 : 12 if size == 20 else 16], "big"
                                )
                            )
                            ok = stream.read(8) == b"\xcf\xfa\xed\xfe\x0c\0\0\x01"
                            break
    if not ok:
        raise ValueError(f"Wrong native architecture for {file.name}.")
    if platform == "darwin" and sys.platform == "darwin":
        subprocess.run(
            ["/usr/bin/codesign", "--verify", "--strict", str(file)], check=True
        )


def verify_cli_wrapper(runtime: Path, target: dict) -> None:
    path = runtime / "bin/misaka.wrap"
    if path.is_symlink() or not path.is_file():
        raise ValueError("Missing desktop CLI wrapper.")
    # Conda paths depend on the platform. All interpreter options and the tools path are fixed.
    lines = path.read_text(encoding="utf-8").splitlines()
    dynamic = ("env=GIT_EXEC_PATH=", "env=GIT_TEMPLATE_DIR=", "env=POPPLER_DATADIR=")
    fixed = [line for line in lines if not line.startswith(dynamic)]
    if fixed != release.cli_wrapper("../" + target["python"], [], desktop=True):
        raise ValueError("Unexpected desktop CLI wrapper. Restage the desktop runtime.")


def verify_native_runtime(runtime: Path, target: dict) -> None:
    platform = target["platform"]
    ext = ".exe" if platform == "win32" else ""
    conda = runtime / ("opt/conda/Library/bin" if ext else "opt/conda/bin")
    _native_binary(runtime / target["python"], platform)
    _native_binary(runtime / "bin" / ("misaka" + ext), platform)
    verify_cli_wrapper(runtime, target)
    for tool in release.BUNDLED_BINARIES:
        _native_binary(runtime / target["tools"] / (tool + ext), platform)
    for tool in ("git", "pdftotext"):
        _native_binary(conda / (tool + ext), platform)
    for folder in (runtime / "python", runtime / "opt/conda"):
        for file in folder.rglob("*"):
            if ext:
                # Git for Windows ships managed .NET assemblies marked i386.
                # Restrict PE checks to loaded Python and native conda libraries.
                native = file.suffix.lower() == ".pyd" or (
                    file.suffix.lower() == ".dll"
                    and file.parent
                    in (conda, runtime / "python", runtime / "python/DLLs")
                )
            else:
                native = file.suffix == ".dylib" or re.search(
                    r"\.so(?:\.[0-9.]+)?$", file.name
                )
            if native and not file.is_dir():
                _native_binary(file, platform, executable=False)


def verify_runtime(runtime: Path, version: str, target_name: str = WINDOWS) -> None:
    target = versions()["targets"][target_name]
    verify_native_runtime(runtime, target)
    major_minor = ".".join(release.tool_versions()["python"].split(".")[:2])
    packages = (
        runtime
        / "python"
        / ("Lib" if target_name == WINDOWS else f"lib/python{major_minor}")
        / "site-packages"
    )
    for name in ("git", "pdftotext"):
        marker = "Library/bin/" if target_name == WINDOWS else "bin/"
        ext = ".exe" if target_name == WINDOWS else ""
        lines = (
            (runtime / "tools" / f"{name}.wrap")
            .read_text(encoding="utf-8")
            .splitlines()
        )
        if [line for line in lines if line.startswith("exec=")] != [
            f"exec=../opt/conda/{marker}{name}{ext}"
        ]:
            raise ValueError(f"Unexpected bundled tool path for {name}.")
    if not (packages / f"misaka-{version}.dist-info/METADATA").is_file():
        raise ValueError("Unexpected runtime version.")
    locked = tomllib.loads((ROOT / "uv.lock").read_text(encoding="utf-8"))["package"]
    pins = {item["name"]: item["version"] for item in locked}
    for dep in ("starlette", "uvicorn", "anthropic", "boto3", "openai", "google-genai", "pyjwt", "cryptography"):
        name = dep.replace("-", "_")
        if not (packages / f"{name}-{pins[dep]}.dist-info/METADATA").is_file():
            raise ValueError(f"Runtime missing locked {name}.")
    for module in ("starlette", "uvicorn", "jwt", "cryptography"):
        if not (packages / module / "__init__.py").is_file():
            raise ValueError(f"Runtime missing {module}.")
    verify_modules(packages)


def embedded_manifest(archive: Path) -> bytes:
    """Read only the packed dist/bundle.json from the length-prefixed ASAR index."""
    with archive.open("rb") as handle:
        prefix = handle.read(16)
        if len(prefix) != 16:
            raise ValueError("Truncated ASAR header.")
        size, header, payload, length = struct.unpack("<IIII", prefix)
        if (
            size != 4
            or header != payload + 4
            or not 0 < length <= header - 8 <= 16 * 1024 * 1024
        ):
            raise ValueError("Invalid ASAR header.")
        try:
            index = json.loads(handle.read(length))
            entry = index["files"]["dist"]["files"]["bundle.json"]
            offset, count = int(entry["offset"]), entry["size"]
        except (KeyError, TypeError, ValueError) as exc:
            raise ValueError("Missing embedded bundle manifest.") from exc
        if offset < 0 or type(count) is not int or not 0 < count <= 16384:
            raise ValueError("Invalid embedded manifest location.")
        handle.seek(8 + header + offset)
        data = handle.read(count)
        if len(data) != count:
            raise ValueError("Truncated embedded manifest.")
        return data


def verify_payload(output: Path, plan: Plan) -> dict:
    target = versions()["targets"][plan.target]
    unpacked = output / target["unpacked"]
    resources = unpacked / target["resources"]
    _native_binary(unpacked / target["executable"], target["platform"])
    if target["platform"] == "darwin":
        if sys.platform != "darwin":
            raise ValueError("Use the native macOS host for signature verification.")
        subprocess.run(
            ["/usr/bin/codesign", "--verify", "--deep", "--strict", str(unpacked)],
            check=True,
        )
    manifest = read_json(output / "bundle.json")
    verify_bundle(resources, manifest, plan)
    verify_runtime(resources / "agent", plan.agent_version, plan.target)
    if (output / "bundle.json").read_bytes() != embedded_manifest(
        resources / "app.asar"
    ):
        raise ValueError("The embedded bundle manifest differs from the sidecar.")
    return manifest


def installer_info(setup: Path) -> dict:
    if setup.is_symlink() or not setup.is_file() or setup.stat().st_size == 0:
        raise ValueError("Missing installer.")
    if setup.suffix == ".exe":
        # The NSIS bootstrapper can be x86 even when its payload must be x64.
        if release._pe_machine(setup) not in (0x14C, 0x8664):
            raise ValueError("Expected the NSIS installer.")
    elif setup.suffix == ".deb":
        architecture = subprocess.check_output(
            ["dpkg-deb", "--field", str(setup), "Architecture"], text=True
        )
        if architecture.strip() != "amd64":
            raise ValueError("Expected an amd64 deb package.")
    elif setup.suffix == ".AppImage":
        _native_binary(setup, "linux")
        with setup.open("rb") as binary:
            binary.seek(8)
            if binary.read(3) != b"AI\x02":
                raise ValueError("Expected a type 2 AppImage.")
    elif setup.suffix == ".dmg":
        subprocess.run(["/usr/bin/hdiutil", "verify", str(setup)], check=True)
    else:
        raise ValueError("Unknown installer format.")
    return {
        "name": setup.name,
        "bytes": setup.stat().st_size,
        "sha256": release._sha256(setup),
    }


def collect(output: Path, plan: Plan, *, verify_only: bool = False) -> None:
    *installers, manifest, sums = asset_names(plan.app_version, plan.target)
    if not verify_only:
        check_available(
            plan.app_version,
            [p.name for p in output.iterdir() if p.name not in installers],
            plan.target,
        )
    target = versions()["targets"][plan.target]
    unpacked = output / target["unpacked"]
    resources = unpacked / target["resources"]
    packages = [installer_info(output / filename) for filename in installers]
    # Normalize notice keys across platforms. On macOS the Electron notices
    # reside under Contents/Resources so they survive copying the .app.
    licenses = {}
    for name in LICENSE_FILES:
        root = (
            resources
            if name.startswith("resources/") or plan.target == "darwin-arm64"
            else unpacked
        )
        licenses[name] = release._sha256(root / name.removeprefix("resources/"))
    report = {
        **verify_payload(output, plan),
        "appVersion": plan.app_version,
        "bundleSha256": release._sha256(output / "bundle.json"),
        "asarSha256": release._sha256(resources / "app.asar"),
        "licenses": licenses,
        "installer": packages[0],
        **({"portable": packages[1]} if len(packages) > 1 else {}),
    }
    encoded = (json.dumps(report, sort_keys=True, indent=2) + "\n").encode()
    checksums = (
        "".join(f"{item['sha256']}  {item['name']}\n" for item in packages)
        + f"{hashlib.sha256(encoded).hexdigest()}  {manifest}\n"
    ).encode()
    for name, data in ((manifest, encoded), (sums, checksums)):
        path = output / name
        if verify_only:
            if path.is_symlink() or path.read_bytes() != data:
                raise ValueError(f"{name} does not match the source pair and payload.")
        else:
            with path.open("xb") as file:
                file.write(data)


def package(
    gui: Path,
    output: Path,
    runtime: Path | None,
    config: dict,
    plan: Plan,
    *,
    nsis_compiler: Path | None = None,
) -> None:
    if plan.target != release.host_target():
        raise ValueError("Build each desktop candidate on its own native host.")
    if output.exists() and any(output.iterdir()):
        raise ValueError("Choose an empty desktop output directory.")
    with tempfile.TemporaryDirectory(prefix="misaka-builder-") as temp:
        env = release.desktop_environment(Path(temp))
        commands = {}
        tools = ["node", "pnpm"]
        if plan.target == WINDOWS:
            # A host-side compiler may be supplied by the pinned offline toolchain.
            # It need not be on PATH and is never included in the candidate.
            compiler = str(nsis_compiler) if nsis_compiler else shutil.which("makensis")
            if (
                not compiler
                or not Path(compiler).is_absolute()
                or not Path(compiler).is_file()
            ):
                raise ValueError("Install NSIS 3.11 on the build machine.")
            if (
                subprocess.check_output(
                    [compiler, "/VERSION"], env=env, text=True
                ).strip()
                != "v3.11"
            ):
                raise ValueError("Use NSIS 3.11 for this GUI.")
            env["MISAKA_NSIS_COMPILER"] = compiler
        for tool in tools:
            executable = shutil.which(tool)
            if not executable:
                raise ValueError(f"Install {tool} on the build machine.")
            commands[tool] = executable
        for tool in ("node", "pnpm"):
            installed = subprocess.check_output(
                [commands[tool], "--version"], cwd=gui, env=env, text=True
            )
            if installed.strip().removeprefix("v") != config[tool]:
                raise ValueError(f"Use {tool} {config[tool]} for this GUI.")
        if runtime is None:
            runtime = release.build(plan.target, desktop=True)
        if output.is_relative_to(runtime):
            raise ValueError("Write the installer outside the runtime.")
        verify_runtime(runtime, plan.agent_version, plan.target)
        # The isolated build home has a different pnpm store. Do not reinstall or
        # purge frozen dependencies while preparing the release.
        subprocess.run([commands["node"], "node_modules/vite/bin/vite.js", "build", "apps/web"],
                       cwd=gui, env=env, check=True)
        env.update(
            MISAKA_BUNDLE_DIR=str(runtime),
            MISAKA_OUTPUT_DIR=str(output),
            MISAKA_AGENT_VERSION=plan.agent_version,
            MISAKA_DESKTOP_VERSION=plan.app_version,
            MISAKA_AGENT_COMMIT=plan.agent_commit,
            MISAKA_GUI_COMMIT=plan.gui_commit,
            MISAKA_DESKTOP_LAYOUT=json.dumps({**config["targets"][plan.target], "signature": plan.signature}),
        )
        if plan.distribution:
            env["MISAKA_DISTRIBUTION"] = "stable"
            for key in ("MISAKA_WINDOWS_CERT_SHA1", "MISAKA_APPLE_IDENTITY", "MISAKA_NOTARY_PROFILE"):
                if os.environ.get(key):
                    env[key] = os.environ[key]
            if plan.target == WINDOWS and shutil.which("signtool"):
                env["MISAKA_SIGNTOOL"] = shutil.which("signtool")
        if os.environ.get("MISAKA_UPDATE_PUBLIC_KEY"):
            env["MISAKA_UPDATE_PUBLIC_KEY"] = os.environ["MISAKA_UPDATE_PUBLIC_KEY"]
        if os.environ.get("MISAKA_ELECTRON_ZIP"):
            # pack.mjs independently checks the pinned archive name and SHA-256.
            env["MISAKA_ELECTRON_ZIP"] = os.environ["MISAKA_ELECTRON_ZIP"]
        if os.environ.get("MISAKA_COMPRESSION") == "lzma":
            env["MISAKA_COMPRESSION"] = "lzma"
        # Run the installed compiler and packager directly. No dependency
        # resolution or opportunistic downloads via npx/npm are needed here.
        for args in (
            ["node_modules/typescript/bin/tsc", "-p", "tsconfig.json"],
            ["build/pack.mjs"],
        ):
            subprocess.run(
                [commands["node"], *args], cwd=gui / "apps/desktop", env=env, check=True
            )
    if resolve_plan(config, gui, clean=True, target=plan.target, distribution=plan.distribution) != plan:
        raise ValueError("Source checkout changed during the build.")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    modes = parser.add_mutually_exclusive_group()
    modes.add_argument(
        "--verify-only",
        action="store_true",
        help="read-only checks; include --output-dir for the assembled files",
    )
    modes.add_argument(
        "--collect-only",
        action="store_true",
        help="audit pack.mjs output and add checksums",
    )
    parser.add_argument(
        "--gui-dir",
        type=Path,
        help="GUI directory (defaults to ROOT/gui in monorepo; pass sibling checkout for legacy mode)",
    )
    parser.add_argument(
        "--target",
        choices=release.DESKTOP_TARGETS,
        help="defaults to the native build host",
    )
    parser.add_argument(
        "--runtime-dir",
        type=Path,
        help="existing native runtime (otherwise build on the current host)",
    )
    parser.add_argument(
        "--output-dir",
        type=Path,
        help="desktop staging directory, separate from CLI archives",
    )
    parser.add_argument(
        "--tag", help="verify the desktop channel tag and pinned source commit"
    )
    parser.add_argument(
        "--existing-assets",
        type=Path,
        help="JSON array of existing prerelease asset names",
    )
    parser.add_argument(
        "--require-signed", action="store_true", help="verify native signatures and final three-platform attestation"
    )
    parser.add_argument("--distribution", action="store_true", help="prepare a native release for external attestation")
    args = parser.parse_args(argv)
    try:
        distribution = args.require_signed or args.distribution
        config = versions()
        target = args.target or release.host_target()
        if target not in config["targets"]:
            raise ValueError("Unsupported desktop target.")
        version = config["desktop_version"]
        has_external_pin = (
            config["gui_commit"] is not None or config["gui_repository"] is not None
        )
        simple_check = args.verify_only and args.output_dir is None
        gui_input = args.gui_dir
        if gui_input is None and not simple_check and not has_external_pin:
            default_gui = ROOT / "gui"
            if default_gui.exists() or _is_link(default_gui):
                gui_input = default_gui
        if distribution and (
            not os.environ.get("MISAKA_UPDATE_PUBLIC_KEY")
            or gui_input is None
            or not args.output_dir
        ):
            raise ValueError(
                "Refusing unsigned release. Supply the pinned update key and both source and output directories."
            )
        tagged = None
        if args.tag is not None:
            if gui_input is None:
                check_commit(config["gui_commit"], "GUI")
            check_tag(args.tag, version, distribution=distribution)
            tagged = git(
                ROOT, "rev-parse", "--verify", f"refs/tags/{args.tag}^{{commit}}"
            )
            if tagged != git(ROOT, "rev-parse", "HEAD"):
                raise ValueError("Agent tag differs from the checkout.")
        if args.existing_assets:
            assets = json.loads(args.existing_assets.read_text(encoding="utf-8-sig"))
            if not isinstance(assets, list) or not all(
                isinstance(name, str) for name in assets
            ):
                raise ValueError("Expected a list of asset names.")
            check_available(version, assets, target)
        if gui_input is None and not simple_check:
            raise ValueError("Specify the matching GUI checkout with --gui-dir.")
        runtime = args.runtime_dir.resolve() if args.runtime_dir else None
        if runtime and (args.verify_only or args.collect_only):
            verify_runtime(runtime, version, target)
        plan = None
        gui = None
        nested_gui = False
        if gui_input is not None:
            plan = resolve_plan(
                config,
                gui_input,
                clean=not simple_check,
                target=target,
                distribution=distribution,
            )
            gui = gui_input.resolve()
            nested_gui = is_nested_gui(gui)
            if distribution:
                for kind, actual in (("GUI", plan.gui_commit), ("AGENT", plan.agent_commit)):
                    if os.environ.get(f"MISAKA_RELEASE_{kind}_COMMIT") != actual:
                        raise ValueError(f"Distribution requires a pinned {kind} commit.")
        if args.tag is not None:
            if nested_gui and not has_external_pin:
                if tagged != plan.agent_commit or tagged != plan.gui_commit:
                    raise ValueError("Tag differs from the monorepo Agent/GUI commit.")
            else:
                check_commit(config["gui_commit"], "GUI")
                if plan is not None:
                    check_gui_commit(config["gui_commit"], plan.gui_commit, require_pin=True)
                    if nested_gui and (
                        tagged != plan.agent_commit or tagged != plan.gui_commit
                    ):
                        raise ValueError("Tag differs from the monorepo Agent/GUI commit.")
        if not simple_check:
            output = (args.output_dir or ROOT / "dist/desktop/candidate").resolve()
            if not args.collect_only and not args.verify_only:
                package(gui, output, runtime, config, plan)
            collect(output, plan, verify_only=args.verify_only)
            if plan.distribution:
                subprocess.run(
                    ["node", str(gui / "apps/desktop/build/signatures.mjs"), "check", str(output), str(SPECS), target],
                    check=True,
                )
            if args.require_signed:
                subprocess.run(
                    ["node", str(gui / "apps/desktop/build/attest.mjs"), "check", str(output)],
                    check=True,
                )
            elif distribution:
                print("Native stage only. A signed update manifest for the selected platforms is still required.")
            print(f"Verified {target} installer, payload and checksums.")
        else:
            print(
                "Verified desktop configuration only. No installer inspected or produced."
            )
        if plan:
            print(
                f"Agent {plan.agent_version} ({plan.agent_commit}), GUI {plan.gui_version} ({plan.gui_commit})."
            )
        if config["gui_commit"] is None and not distribution and not nested_gui:
            print("Local only. GUI remote revision unpinned. Release disabled.")
        return 0
    except (
        OSError,
        KeyError,
        ValueError,
        TypeError,
        subprocess.CalledProcessError,
    ) as exc:
        raise SystemExit(f"Desktop check failed: {exc}") from exc


if __name__ == "__main__":
    raise SystemExit(main())
