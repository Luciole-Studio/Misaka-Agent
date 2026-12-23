"""Create and remove durable Sister profiles."""
import json
import os
import re
import shutil
import sys
import uuid
from contextlib import contextmanager, nullcontext
from contextvars import ContextVar

from misaka.config import profiles
from misaka.config.product import (
    CFG,
    SISTER_STAGING_PREFIX,
    ProfilePermissionError,
    current_config,
    sisters,
)
from misaka.core.moments import CoreCommand

ACTIVE = ("running", "review", "ready", "todo", "blocked", "triage")
DEFAULT_CHOICE = "default (use global setting)"
CUSTOM_CHOICE = "Custom…"
PIN_EXAMPLE = "anthropic/claude-opus-5"
ELEVATED_CREATION_QUESTION = "Create Sister profiles with administrator permissions?"


def _runtime():
    """The home's models and credentials, for the CLI, which has no session to borrow them from."""
    import asyncio

    from misaka.core.model_runtime import ModelRuntime
    return asyncio.run(ModelRuntime.create())


def model_choices(runtime):
    """The pinning menu: the global default, then what the sessions' own runtime can run on the
    product provider (builtin catalog plus models.json) as ``provider/id`` references -- the
    shape a pin is stored in -- then a free-form reference."""
    provider = current_config()["provider"]
    mine = sorted({f"{m.provider}/{m.id}" for m in runtime.getAvailableSnapshot() if m.provider == provider})
    return [DEFAULT_CHOICE, *mine, CUSTOM_CHOICE]


def resolve_pin(model, runtime):
    """The canonical ``provider/id`` for a pin the user typed or picked.

    A bare ID resolves on the product provider. A raw ID that itself contains slashes
    (``anthropic/claude-opus-4`` on a gateway) resolves through the catalog rather than being
    split at its first slash: the segment before the slash is usually a vendor name that is
    also a real provider, so splitting would silently pin the model to that provider's
    account. Raises ``ValueError`` naming the candidates when the reference is ambiguous,
    or when it is unknown.
    """
    return profiles.resolve_model_reference(model, runtime, fallback_provider=current_config()["provider"])

SOUL_TEMPLATE = """# Misaka {sid}

You are Sister {sid} of the MISAKA Network.
"""

DESCRIBE_TEMPLATE = """---
# Last Order uses this one-line summary to choose a Sister for a task.
description: {specialty}
# Describe expertise and suitable tasks in the body below. The Sister's personality belongs in SOUL.md.
---
{specialty_line}
"""


_WINDOWS_RESERVED_NAMES = frozenset({
    "con", "prn", "aux", "nul",
    *(f"com{i}" for i in range(1, 10)),
    *(f"lpt{i}" for i in range(1, 10)),
})


def _valid(sid):
    return bool(re.fullmatch(r"[\w][\w.-]*", sid or "")) and sid not in {"last-order", "last_order"}


def _valid_new(sid):
    if not (_valid(sid) and sid.isascii()) or sid.lower() in {"last-order", "last_order"}:
        return False
    if sys.platform == "win32":
        return not sid.endswith(".") and sid.split(".", 1)[0].lower() not in _WINDOWS_RESERVED_NAMES
    return True


def profile_root(root=None):
    """Resolve the Sister directory at the start of a profile operation."""
    return os.path.abspath(os.path.expanduser(root or CFG["profiles_root"]))


def roster_names(root=None):
    return sorted(sisters(profile_root(root)))


def _windows_elevated():
    from misaka.utils.windows_security import is_windows_elevated

    return is_windows_elevated()


_confirmed_root = ContextVar("confirmed_sister_profile_root", default=None)


@contextmanager
def confirmed_elevation(root):
    """Scope explicit consent to a single operation and its intended profile root."""
    token = _confirmed_root.set(profile_root(root))
    try:
        yield
    finally:
        _confirmed_root.reset(token)


def heal_windows_profile_acl(path):
    """Grant the current Windows user modify rights on ``path`` so Explorer/Obsidian can access it."""
    from misaka.utils.windows_security import heal_windows_acl

    return heal_windows_acl(path)


def elevation_notice(root):
    root = profile_root(root)
    if root != _confirmed_root.get() and _windows_elevated():
        return (
            f"This Windows process is elevated. Use a regular terminal to create Sisters in {root}. "
            "If you choose to continue here, MISAKA will automatically grant read/write access back to your user account "
            "so File Explorer and Obsidian can open their profiles."
        )
    return None


def confirm_elevation_in_terminal(notice, *, interactive):
    print(notice, file=sys.stderr)
    if not interactive:
        return False
    try:
        return input(f"{ELEVATED_CREATION_QUESTION} [y/N] ").strip().casefold() in {"y", "yes"}
    except (EOFError, KeyboardInterrupt):
        return False


def card_counts(sid, db_path=None):
    """Count a Sister's task cards by status."""
    from misaka.config import CFG
    from misaka.core.platform import tasks as board_db
    path = os.path.expanduser(db_path or CFG["db"])
    if not os.path.exists(path):
        return {}
    con = board_db.connect(path)
    try:
        rows = con.execute(
            "SELECT status, COUNT(*) FROM tasks WHERE assignee=? OR reviewer=? GROUP BY status",
            (sid, sid),
        ).fetchall()
        return {r[0]: r[1] for r in rows}
    finally:
        con.close()


def _creation_problem(sid, root):
    if not _valid_new(sid):
        return (
            f"Invalid Sister ID '{sid}'; use ASCII letters, numbers, '.', '_', or '-', "
            "and avoid the Last Order role names. On Windows, also avoid trailing dots and device names."
        )
    prof = os.path.join(root, sid)
    if os.path.lexists(prof):
        return f"Sister {sid} is already registered: {prof}"
    return None


def create_sister(sid, root=None, specialty=None, model=None, thinking=None, runtime=None):
    """Create a Sister profile and return ``(success, message)``."""
    root = profile_root(root)
    if problem := _creation_problem(sid, root):
        return False, problem
    if notice := elevation_notice(root):
        return False, notice
    prof = os.path.join(root, sid)
    pin = None
    if model:
        try:
            pin = resolve_pin(model, runtime if runtime is not None else _runtime())
        except ValueError as error:
            return False, f"Sister {sid} was not created: {error}"
    if thinking:
        from misaka.cli.args import VALID_THINKING_LEVELS
        if thinking not in VALID_THINKING_LEVELS:
            return False, (f"Sister {sid} was not created: unknown thinking level {thinking!r} "
                           f"(choose {', '.join(VALID_THINKING_LEVELS)})")
    # Create with normal inherited permissions in the same parent. Only publish complete profiles.
    stage_name = SISTER_STAGING_PREFIX + uuid.uuid4().hex
    stage = os.path.join(root, stage_name)
    staged = False
    try:
        root_existed = os.path.isdir(root)
        os.makedirs(root, exist_ok=True)
        os.mkdir(stage)
        staged = True
        ok, note = _write_sister(sid, root, stage_name, specialty, pin, thinking)
        if not ok:
            return False, note.replace(stage, prof)
        if os.path.lexists(prof):
            return False, f"Sister {sid} is already registered: {prof}"
        os.rename(stage, prof)
        staged = False
        if _windows_elevated():
            heal_warnings = []
            # Granting the whole root would hand modify rights over every existing Sister; only a root
            # this call had to create is repaired here.
            if not root_existed:
                root_ok, root_err = heal_windows_profile_acl(root)
                if not root_ok:
                    heal_warnings.append(f"root: {root_err}")
            healed, heal_err = heal_windows_profile_acl(prof)
            if not healed:
                heal_warnings.append(f"profile: {heal_err}")
            try:
                probe = os.path.join(prof, f".acl-probe-{uuid.uuid4().hex}")
                try:
                    with open(probe, "wb") as f:
                        f.write(b"ok")
                finally:
                    if os.path.exists(probe):
                        os.unlink(probe)
            except OSError as rw_err:
                heal_warnings.append(f"read/write check failed: {rw_err}")
            if heal_warnings:
                note = (f"{note}Warning: automatic Windows permission repair reported issues ({'; '.join(heal_warnings)}). "
                        "Run 'misaka doctor --fix-permissions' or ask Last Order to repair the folder. ")
    except PermissionError as error:
        path = os.fsdecode(error.filename or prof).replace(stage, prof)
        return False, str(ProfilePermissionError("write Sister profile at", path))
    except OSError:
        if os.path.lexists(prof):
            return False, f"Sister {sid} is already registered: {prof}"
        raise
    finally:
        if staged:
            shutil.rmtree(stage, ignore_errors=True)
    return True, (
        f"Sister {sid} was added to the roster. {note}Profile: {prof} -- "
        f"DESCRIBE.md (what Last Order routes to her), SOUL.md (her voice), "
        f"settings.json (her pinned model, her default thinking level; /model and "
        f"/thinking with Ctrl+S in her window write them), mcp.json (her MCP servers), "
        f"skills/ (link skills here). Use /sister {sid} to switch to this Sister."
    )


def _write_sister(sid, root, stage_name, specialty, pin, thinking):
    prof = os.path.join(root, stage_name)
    os.mkdir(os.path.join(prof, "skills"))
    specialty = (specialty or "").strip()
    with open(os.path.join(prof, "SOUL.md"), "w", encoding="utf-8") as f:
        f.write(SOUL_TEMPLATE.format(sid=sid))
    with open(os.path.join(prof, "DESCRIBE.md"), "w", encoding="utf-8") as f:
        f.write(DESCRIBE_TEMPLATE.format(
            specialty=json.dumps(specialty, ensure_ascii=False), specialty_line=specialty))
    written, _body = describe(stage_name, root=root)
    if (written or "") != specialty:
        return False, (f"Sister {sid} was not created: her DESCRIBE.md did not read back "
                       f"({written or 'no description'}).")
    pinned = ""
    if pin:
        profiles.persist_role_default_model(prof, pin, strict=True)
        pinned = f"Pinned model: {pin}. "
    if thinking:
        profiles.persist_role_thinking_level(prof, thinking)
        pinned += f"Default thinking level: {thinking}. "
    return True, pinned


def _read_by_hand(raw):
    """``(description, body)`` of a DESCRIBE.md whose frontmatter YAML could not parse, read as
    plain text: the ``description:`` line, and everything after the closing ``---``. 0.18.7 kept
    the description and dropped the body, so Last Order routed the Sister without her profile."""
    lines = raw.split("\n")
    if not lines or lines[0].strip() != "---":
        return None, None
    description = None
    for number, line in enumerate(lines[1:], start=1):
        if line.strip() == "---":
            return description, "\n".join(lines[number + 1:]).strip() or None
        if description is None and line.startswith("description:"):
            value = line[len("description:"):].strip()
            if len(value) >= 2 and value[0] == value[-1] and value[0] in "\"'":
                value = value[1:-1]
            description = value or None
    return None, None


def _read_profile_text(path):
    """Read profile text as UTF-8 (text mode first), falling back to GB18030 for Windows GBK files."""
    from misaka.core.network.profile_summary import decode_profile_bytes

    try:
        with open(path, encoding="utf-8-sig") as f:
            text = f.read()
        return text, "utf-8", text.encode("utf-8")
    except UnicodeDecodeError:
        with open(path, "rb") as f:
            raw_bytes = f.read()
        text, enc = decode_profile_bytes(raw_bytes)
        return text.replace("\r\n", "\n").replace("\r", "\n"), enc, raw_bytes


def read_soul(sid, root=None, *, require_readable=False):
    """Return ``(text, encoding_used, raw_bytes)`` for a Sister's SOUL.md."""
    path = os.path.join(profile_root(root), sid, "SOUL.md")
    try:
        text, enc, raw_bytes = _read_profile_text(path)
        return text.strip() or None, enc, raw_bytes
    except (OSError, UnicodeDecodeError):
        if require_readable:
            raise
        return None, "utf-8", b""


def describe_with_meta(sid, root=None, *, include_access_path=True, require_readable=False):
    """Return ``(description, body, encoding_used, raw_bytes)`` for DESCRIBE.md."""
    from misaka.utils.frontmatter import parseFrontmatter

    path = os.path.join(profile_root(root), sid, "DESCRIBE.md")
    try:
        raw, enc, raw_bytes = _read_profile_text(path)
    except (OSError, UnicodeDecodeError) as error:
        if require_readable:
            raise
        if isinstance(error, PermissionError):
            message = str(ProfilePermissionError("read", path)) if include_access_path else "Permission denied reading DESCRIBE.md"
            return message, None, "utf-8", b""
        if isinstance(error, UnicodeDecodeError):
            return f"DESCRIBE.md could not be read ({' '.join(str(error).split())})", None, "utf-8", b""
        return None, None, "utf-8", b""
    try:
        parsed = parseFrontmatter(raw)
    except ValueError as error:
        description, body = _read_by_hand(raw)
        return description or f"DESCRIBE.md could not be read ({' '.join(str(error).split())})", body, enc, raw_bytes
    desc = str(parsed.frontmatter.get("description") or "").strip()
    return desc or None, parsed.body.strip() or None, enc, raw_bytes


def describe(sid, root=None, *, include_access_path=True, require_readable=False):
    """Return the description and body. A required read propagates file and decoding errors."""
    desc, body, _enc, _raw = describe_with_meta(
        sid, root=root, include_access_path=include_access_path, require_readable=require_readable,
    )
    return desc, body


def describe_line(sid, root=None):
    """Return a concise roster description."""
    from misaka.core.skills.index import truncate_skill_description
    desc, _ = describe(sid, root, include_access_path=False)
    return truncate_skill_description(desc) if desc else None


def allies():
    """The allies this home enables that can start on this machine, by name (``ally.presets``)."""
    from misaka.core.network.ally import presets
    return {name: ally for name, ally in presets.configured().items() if presets.unavailable(ally) is None}


def executors(root=None):
    """Who a card may be assigned to: the Sisters, and the usable allies."""
    return set(roster_names(root)) | set(allies())


def _ally_entry(ally):
    return {"id": ally.name, "profile": "",
            "description": f"Ally -- an external agent misaka drives over ACP, not a Sister: {ally.description}"}


def coordinator_profile(entry, *, root=None, allow_background=False, owner=None):
    """LO's routing summary, backed by fingerprint-cached summaries with structural fallback."""
    from misaka.core.network.profile_summary import get_summary

    fingerprint = entry.get("profile_fingerprint")
    if "profile_fingerprint" in entry:
        root = (root or entry.get("profile_root")) if fingerprint else None
    info = get_summary(
        entry["id"],
        root,
        description=entry.get("description"),
        describe_body=entry.get("profile"),
        soul_body=entry.get("soul"),
        describe_bytes=entry.get("describe_bytes"),
        soul_bytes=entry.get("soul_bytes"),
        fingerprint=fingerprint,
        allow_background=allow_background,
        owner=owner,
    )
    out = {
        "id": entry["id"],
        "description": entry.get("description") or "",
        "summary": info["summary"],
    }
    if entry.get("status"):
        out["status"] = entry["status"]
    return out


def _profile_read_error(error):
    if isinstance(error, FileNotFoundError):
        return "missing"
    if isinstance(error, PermissionError):
        return "permission_denied"
    if isinstance(error, UnicodeDecodeError):
        return "decode_error"
    return "read_error"


def read_catalog_profile(sid, root, *, private_view=False):
    """A shared card admits only permitted sources. A direct profile view can still read both files."""
    from misaka.core.network.profile_summary import profile_fingerprint, share_soul

    shared = share_soul(sid)

    errors = {}
    description, body, desc_enc, desc_bytes = None, None, "utf-8", b""
    soul, soul_enc, soul_bytes = None, "utf-8", b""
    try:
        description, body, desc_enc, desc_bytes = describe_with_meta(
            sid, root, include_access_path=False, require_readable=True,
        )
    except (OSError, UnicodeDecodeError) as error:
        errors["DESCRIBE.md"] = _profile_read_error(error)
    if private_view or shared:
        try:
            soul, soul_enc, soul_bytes = read_soul(sid, root, require_readable=True)
        except (OSError, UnicodeDecodeError) as error:
            errors["SOUL.md"] = _profile_read_error(error)

    status = next((kind for kind in ("permission_denied", "decode_error", "read_error") if kind in errors.values()), None)
    fingerprint = None if status else profile_fingerprint(desc_bytes, soul_bytes if shared else None)
    encodings = {"DESCRIBE.md": desc_enc, "SOUL.md": soul_enc}
    if status is None and any(encoding != "utf-8" for encoding in encodings.values()):
        status = "encoding_compat"
    entry = {
        "id": sid,
        "description": description or "",
        "profile": body or "",
        "soul": soul,
        "profile_root": root,
        "profile_fingerprint": fingerprint,
        "shares_soul": shared,
    }
    if status:
        entry["status"] = status
    return entry, errors, encodings


def routing_catalog(root=None, *, owner=None):
    """Public routing summaries, from the fingerprint cache.

    Dispatch-only lookups never schedule work. A live session may refresh a
    stale card when the user has explicitly configured a summary model.
    """
    root = profile_root(root)
    out = []
    for sid in roster_names(root):
        if not _valid(sid):
            continue
        entry, errors, _ = read_catalog_profile(sid, root)
        projected = coordinator_profile(entry, allow_background=owner is not None, owner=owner)
        if errors.get("DESCRIBE.md") == "permission_denied":
            projected["description"] = "Permission denied reading DESCRIBE.md"
        out.append(projected)
    return out + [coordinator_profile(_ally_entry(ally)) for ally in allies().values()]


def capability_catalog(root=None, *, workspace=None, platform="cli"):
    """The coordinator's catalog, using the same layered Skill index as a Sister.

    These are configured capabilities, not a claim that every credential or
    script dependency is ready. No Sister runtime or extension is started to
    discover the catalog. Detailed profiles stay readable at profile_path.
    """
    from misaka.core.skills import index, layers, visibility

    root = profile_root(root)
    out = []
    for sid in roster_names(root):
        if not _valid(sid):
            continue
        profile = os.path.join(root, sid)
        entry, errors, _ = read_catalog_profile(sid, root)
        if errors.get("DESCRIBE.md") == "permission_denied":
            entry["description"] = "Permission denied reading DESCRIBE.md"
        entries = index.runtime_build(layers.skill_roots(profile, cwd=workspace), platform=platform,
                                      detect=visibility.environment_detector(kind="card"))
        out.append({**entry,
                    "profile_path": os.path.join(profile, "DESCRIBE.md"),
                    "skills": [{"name": e.get("runtime_name", e["name"]), "description": e["description"],
                                "path": e["path"], "layer": e["layer"]} for e in entries]})
    return out + [{**_ally_entry(ally), "profile_path": None, "skills": []} for ally in allies().values()]


def remove_sister(sid, root=None, db_path=None):
    """Remove a Sister profile unless it has active cards; return ``(success, message)``."""
    root = profile_root(root)
    prof = os.path.join(root, sid)
    if not _valid(sid) or not os.path.isdir(prof):
        return False, f"Sister '{sid}' is not in the roster. Use /sister to list available Sisters."
    counts = card_counts(sid, db_path)
    live = {k: v for k, v in counts.items() if k in ACTIVE}
    if live:
        return False, f"Sister {sid} still has unfinished cards ({live}); finish, reassign or delete them before removal."
    shutil.rmtree(prof)
    rest = ','.join(f"{k}×{v}" for k, v in sorted(counts.items())) or 'none'
    return True, f"Sister {sid} was removed. Historical cards ({rest}), workspaces, and transcripts were preserved."


def commands():
    """``/create`` and ``/remove`` as the part's commands."""
    async def create_cmd(args, ctx):
        root = profile_root()
        sid = (args or "").strip()
        if not sid:
            sid = await ctx.ui.input("New Sister ID", "For example: 10033")
            sid = (sid or "").strip()
            if not sid:
                ctx.ui.notify("Creation cancelled: no Sister ID was entered.", "info")
                return
        if problem := _creation_problem(sid, root):
            ctx.ui.notify(problem, "error")
            return
        specialty = await ctx.ui.input(
            f"Describe Sister {sid}'s specialty for Last Order's task routing.",
            "For example: Finds and evaluates Soviet archival sources.")
        if specialty is None:
            ctx.ui.notify("Creation cancelled.", "info")
            return
        runtime = ctx.modelRegistry.modelRuntime
        model_pick = await ctx.ui.select(f"Choose a model for Sister {sid}", model_choices(runtime))
        if model_pick is None:
            ctx.ui.notify("Creation cancelled.", "info")
            return
        model = None
        if model_pick == CUSTOM_CHOICE:
            model = await ctx.ui.input("Model (provider/model)", f"For example: {PIN_EXAMPLE}")
            if model is None:
                ctx.ui.notify("Creation cancelled.", "info")
                return
            model = model.strip() or None
        elif model_pick != DEFAULT_CHOICE:
            model = model_pick
        if model:
            try:
                model = resolve_pin(model, runtime)
            except ValueError as error:
                ctx.ui.notify(f"Sister {sid} was not created: {error}", "error")
                return
        from misaka.cli.args import VALID_THINKING_LEVELS
        thinking_pick = await ctx.ui.select(f"Choose Sister {sid}'s default thinking level",
                                            [DEFAULT_CHOICE, *VALID_THINKING_LEVELS])
        if thinking_pick is None:
            ctx.ui.notify("Creation cancelled.", "info")
            return
        thinking = None if thinking_pick == DEFAULT_CHOICE else thinking_pick
        summary = (f"Specialty: {specialty.strip() or 'not specified'} | Model: {model or 'global default'}"
                   f" | Thinking: {thinking or 'global default'}\n{os.path.join(root, sid)}")
        notice = elevation_notice(root)
        if notice:
            selection = await ctx.ui.select(f"{ELEVATED_CREATION_QUESTION}\n{notice}\n{summary}", ["No", "Yes"])
            approved = selection == "Yes"
        else:
            approved = await ctx.ui.confirm(f"Create Sister {sid}?", summary)
        if not approved:
            ctx.ui.notify("Creation cancelled.", "info")
            return
        with confirmed_elevation(root) if notice else nullcontext():
            ok, msg = create_sister(sid, root=root, specialty=specialty, model=model, thinking=thinking, runtime=runtime)
        ctx.ui.notify(msg, "info" if ok else "error")

    async def remove_cmd(args, ctx):
        root, db_path = profile_root(), CFG["db"]
        raw = (args or "").strip()
        force = raw.endswith("!")
        sid = raw.rstrip("!").strip()
        if not sid:
            names = roster_names(root)
            if not names:
                ctx.ui.notify('The roster is empty.', "info")
                return
            sid = await ctx.ui.select("Choose a Sister to remove", names)
            if not sid:
                return
        if sid == (os.environ.get("MISAKA_WHO") or "last-order"):
            ctx.ui.notify(
                f"Sister {sid} cannot remove its own active profile. Switch to Last Order first.",
                "error",
            )
            return
        if not force:
            counts = card_counts(sid, db_path)
            rest = ','.join(f"{k}×{v}" for k, v in sorted(counts.items())) or 'none'
            ok = await ctx.ui.confirm(
                f"Remove Sister {sid}?",
                f"Delete the profile and mounted skills. Historical cards ({rest}) and workspaces remain.")
            if not ok:
                return
        ok, msg = remove_sister(sid, root, db_path)
        ctx.ui.notify(msg, "info" if ok else "error")

    return [
        CoreCommand("create", "Create a Sister profile with an ID, description, and model.", create_cmd),
        CoreCommand("remove", "Remove a Sister profile; task history and workspaces remain, and active Sisters are protected.", remove_cmd),
    ]


class RosterPart:
    """Only Last Order grows or prunes the Sister roster: two commands, no tools."""

    def __init__(self):
        self.tools = []
        self.commands = commands()


def cli_create(sid=None, desc=None, model=None, root=None, thinking=None):
    """Create a Sister interactively when optional fields are omitted."""
    root = profile_root(root)
    interactive = sys.stdin.isatty()
    if not sid:
        if not interactive:
            print("Missing Sister ID: misaka create <id>")
            return 1
        sid = input("Sister ID (for example, 10033): ").strip()
        if not sid:
            print("Creation cancelled.")
            return 1
    if problem := _creation_problem(sid, root):
        print(problem)
        return 1
    notice = elevation_notice(root)
    if notice and not confirm_elevation_in_terminal(notice, interactive=interactive and sys.stdout.isatty()):
        return 1
    if desc is None and interactive:
        desc = input("Specialty for Last Order's task routing (optional): ").strip()
    if model is None and interactive:
        model = input(f"Pinned model as provider/model, such as {PIN_EXAMPLE} (blank uses the global default): ").strip()
    if thinking is None and interactive:
        thinking = input("Default thinking level: off, minimal, low, medium, high, xhigh or max "
                         "(blank uses the global default): ").strip()
    with confirmed_elevation(root) if notice else nullcontext():
        ok, msg = create_sister(sid, root=root, specialty=desc or None, model=model or None, thinking=thinking or None)
    print(msg)
    return 0 if ok else 1


def cli_remove(sid, yes=False, root=None, db_path=None):
    """Remove a Sister, asking for confirmation when interactive."""
    root, db_path = profile_root(root), db_path or CFG["db"]
    if not yes:
        counts = card_counts(sid, db_path)
        rest = ','.join(f"{k}×{v}" for k, v in sorted(counts.items())) or 'none'
        if not sys.stdin.isatty():
            print(f"Use --yes for non-interactive removal (Sister {sid} historical cards: {rest}).")
            return 1
        answer = input(
            f"Remove Sister {sid} and delete its profile? Historical cards ({rest}) remain. [y/N] "
        )
        if answer.strip().lower() not in {"y", "yes"}:
            print("Removal cancelled.")
            return 1
    ok, msg = remove_sister(sid, root=root, db_path=db_path)
    print(msg)
    return 0 if ok else 1
