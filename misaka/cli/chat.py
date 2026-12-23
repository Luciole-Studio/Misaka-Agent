"""Foreground chat: ``misaka chat`` talks to Last Order or to one Sister.

Runs the engine's interactive mode in-process; extensions are registered as
factories rather than mounted from ``-e`` files.
"""
import asyncio
import json
import os
import sys
from contextlib import nullcontext
from pathlib import Path
from time import monotonic

from misaka.config import current_config, home, profiles, sessions, sisters
from misaka.config.product import ProfilePermissionError


def assembly(who, cfg=None):
    """Shared role setup for foreground chat and the DM loop.

    Returns ``(profile_dir, default_model)``; exits if ``who`` is not a known Sister.
    Persona text is not resolved here (``config.identity``), and neither are skills:
    the skills extension discovers them from the session spec."""
    cfg = cfg or current_config()
    if who:
        prof = os.path.join(cfg["profiles_root"], who)
        if not os.path.isdir(prof):
            try:
                known = ", ".join(sorted(sisters()))
            except ProfilePermissionError as error:
                sys.exit(str(error))
            sys.exit(f"Unknown Sister {who!r}. Roster: {known}")
        return prof, profiles.pinned_model(prof) or cfg["default_model"]
    prof = os.path.join(cfg["roles_root"], "last_order")
    return prof, cfg["lo_model"]


def resolve_session(session, who):
    """The engine's own resolution (path, id prefix in this folder's bucket, then any bucket), done
    once, here, before the folder changes -- so a prefix is not mistaken for a file and a relative
    path is not resolved twice. Returns the absolute session file."""
    from misaka.cli.engine import resolveSessionPath
    explicit_path = "/" in session or "\\" in session or session.endswith(".jsonl")
    bucket = None
    if not explicit_path:
        bucket = sessions.chat_dir(who, os.getcwd())
    resolved = asyncio.run(resolveSessionPath(session, os.getcwd(), bucket))
    if not resolved.path:
        sys.exit(f"No session found matching '{session}'.")
    return resolved.path


def launch(who, model=None, cont=False, pick=False, session=None, read_only=False, catalog=None, attach=False, skills=None,
           *, diagnostics=False, expect_session_id=None, research_reopen=None):
    """Open chat; only the writable form assembles an agent. ``who=None`` means Last Order."""
    from misaka.core.session_manager import readSessionHeader
    if expect_session_id is not None and not attach:
        sys.exit("--expect-session-id requires --attach.")
    if not sys.stdin.isatty():
        sys.exit("misaka chat needs a terminal; stdin is not a TTY.\n"
                 "For a scripted, non-interactive turn use `misaka dm <who> \"<message>\"`.")
    if read_only or attach:
        if diagnostics:
            sys.exit("--diagnostics requires a writable chat session.")
        access = "--attach" if attach else "--read-only"
        if read_only and not attach and cont and not (session or catalog):
            if model is not None or pick or skills:
                sys.exit("chat --read-only -c opens the latest saved session; omit --model, --pick and --skills.")
            from misaka.core.session_manager import findMostRecentSession
            recent = findMostRecentSession(sessions.chat_dir(who, os.getcwd()), os.getcwd())
            if not recent:
                sys.exit("No saved session found for this folder to open read-only.")
            path = recent
        else:
            if not (session or catalog) or (session and catalog):
                hint = " (or -c for the latest session)" if read_only else ""
                sys.exit(f"chat {access} needs exactly one of --session or --catalog{hint}.")
            if who is not None or model is not None or cont or pick or skills:
                sys.exit(f"chat {access} opens the original session; omit --as, --model, --continue and --pick.")
            path = session or catalog
            if session and not ("/" in session or "\\" in session or session.endswith(".jsonl")):
                path = resolve_session(session, None)
        from misaka.config.engine import get_agent_dir
        from misaka.core.settings_manager import SettingsManager
        from misaka.modes.interactive.conversation import Conversation
        from misaka.ui.tui import ProcessTerminal, TuiMainScreen

        settings = SettingsManager.create(os.getcwd())
        ui = TuiMainScreen(ProcessTerminal(), settings.getShowHardwareCursor(), get_agent_dir())
        ui.setClearOnShrink(settings.getClearOnShrink())
        screen = Conversation(ui, settings, os.getcwd())
        try:
            return asyncio.run(follow_session(screen, Path(path).expanduser().absolute(), catalog=bool(catalog),
                                             **({"attach": True, "expect_session_id": expect_session_id} if attach else {})))
        except KeyboardInterrupt:
            return 0
        except (OSError, ValueError) as error:
            sys.exit(str(error))
    if catalog:
        sys.exit("--catalog requires --attach or --read-only.")
    if session:
        session = resolve_session(session, who)
        header = readSessionHeader(session)
        folder = header.get("cwd")
        if not folder or not os.path.isdir(folder):
            sys.exit(f"Cannot resume {session}: its folder {folder or '(unknown)'} no longer exists.")
        os.chdir(folder)
    cfg = current_config()
    prof, _model_default = assembly(who, cfg)
    sess = sessions.chat_dir(who, os.getcwd())
    if who:
        title = f"MISAKA · {who}"
    else:
        title = "MISAKA · Last Order"
    from misaka.core.skills.vendor.startup import _normalize_skills
    from misaka.core.wiring import role_session_setup

    flags, session_assembly, env = role_session_setup(
        prof, os.getcwd(), model=model, receive_messages=True,
        startup_skills=_normalize_skills(skills))
    flags += ["--session-dir", sess]
    if session:
        flags += ["--session", session]
    elif pick:
        flags.append("-r")
    elif cont:
        flags.append("-c")

    if who:
        from misaka.core.network.roster import describe_line
        blurb = (describe_line(who, root=cfg["profiles_root"])
                 or "Ask her to read papers, look things up, or get work done.")
    tagline = ("Last Order, Misaka Network coordinator, standing by. She asks questions, splits work into cards, and calls Sisters once you approve. /sister shows the roster; /sister 10032 opens a direct chat."
               if not who else
               f"Sister {who} online: {blurb} (/sister shows the roster; /sister <id> opens a direct chat)")
    os.environ.update({
        "MISAKA_APP_TITLE": title, "MISAKA_TAGLINE": tagline,
        **env,
        "MISAKA_INPUT_HISTORY": str(home.path("input_history") / f"{who or 'last-order'}.json")})

    if research_reopen and session and who is None and os.environ.get("MISAKA_NET_PANE"):
        from misaka.core.research.wiring.research import ResearchPart
        for part in session_assembly.parts:
            if isinstance(part, ResearchPart):
                part.panel_reopen = tuple(research_reopen)

    from misaka.cli.engine import main as engine_main
    from misaka.core.runtime_trace import trace_scope
    from misaka.utils import loop_watchdog
    loop_watchdog.configure("chat", exit_on_stall=False)
    with trace_scope(None, True) if diagnostics else nullcontext():
        sys.exit(asyncio.run(loop_watchdog.watched(engine_main(flags, session_assembly.engine_options()))))


def _display_value(value):
    """Saved strings are content, not terminal control instructions."""
    from misaka.utils.ansi import stripAnsi

    if isinstance(value, str):
        return "".join(ch for ch in stripAnsi(value) if ch in "\n\t" or ch.isprintable())
    if isinstance(value, list):
        return [_display_value(item) for item in value]
    if isinstance(value, dict):
        return {key: _display_value(item) for key, item in value.items()}
    return value


def read_session_snapshot(path):
    from misaka.core.session_history import read_bytes
    from misaka.core.session_manager import _parse_jsonl_entries, buildDisplayEntries

    data = read_bytes(path)
    entries = _parse_jsonl_entries(data[:data.rfind(b"\n") + 1].decode("utf-8"), strict=True)
    if not entries or entries[0].get("type") != "session" or not isinstance(entries[0].get("id"), str):
        raise ValueError("Waiting for a complete session header")
    header, *entries = _display_value(entries)
    return header, buildDisplayEntries(entries)


def _path_stamp(path):
    st = Path(path).stat()
    return (st.st_ino, st.st_mtime_ns, st.st_size)


async def _sync_disconnected_transcript(screen, saved_path, session_id, fallback_stamp):
    if not saved_path or not os.path.isfile(saved_path):
        return None, False
    try:
        current = _path_stamp(saved_path)
    except OSError:
        return None, False
    if current == fallback_stamp:
        return fallback_stamp, False
    try:
        info, entries = await asyncio.to_thread(read_session_snapshot, Path(saved_path))
    except (OSError, ValueError):
        return None, False
    if info["id"] == session_id:
        screen.updateEntries(entries)
        return current, True
    return current, False


async def _attached_snapshot(record, session_id, cursor, stream_cursor):
    from misaka.core.session_control import request

    if (record.get("id") != session_id or not record.get("instance")
            or not record.get("control") or record.get("state") == "saved"):
        raise ValueError("No live input endpoint is registered for the original session.")
    snapshot = await request(record, "snapshot", cursor=cursor, stream_cursor=stream_cursor)
    if not isinstance(snapshot, dict) or snapshot.get("id") != session_id:
        raise ValueError("The input endpoint belongs to another session.")
    return _display_value(snapshot)


async def follow_session(screen, path, *, catalog=False, attach=False, expect_session_id=None):
    """One conversation screen; attach sends input to its owner, history only reads."""
    from misaka.core.keybindings import KeybindingsManager
    from misaka.core.platform import processes
    from misaka.core.research.recovery import for_session_file, observe_session_file
    from misaka.core.settings_manager import SettingsManager
    from misaka.modes.interactive.components.keybinding_hints import keyHint
    from misaka.modes.interactive.theme.theme import initTheme, theme
    from misaka.ui.tui import Text, matchesKey, setCapabilityOverrides, setKeybindings

    closed = asyncio.Event()
    keybindings = KeybindingsManager.create()
    setKeybindings(keybindings)
    initTheme(screen.settingsManager.getTheme())
    setCapabilityOverrides(screen.settingsManager.getTerminalCapabilityOverrides())
    header, notice = Text("", 1, 1), Text("", 1, 1)
    screen.headerContainer.addChild(header)
    screen.statusContainer.addChild(notice)
    footer_text = "Read-only · saved messages · " + " · ".join((
        keyHint("app.tools.expand", "tools"), keyHint("app.thinking.toggle", "thinking"),
        "Ctrl+C/D closes window",
    ))
    disconnected_footer = "Original owner disconnected · reconnecting · Ctrl+C/D detaches"
    screen.footer = Text("", 1, 1)
    owner, pending_initial, cursor, stream_cursor, sending = None, None, None, None, set()
    stamp = fallback_stamp = session_id = None
    saved_path = None
    recovery_hint = None
    hint_checked = False
    watch_recovery = False
    next_hint_check = 0.0
    receipt = ""
    unconfirmed = {}
    last_notice = None
    last_footer = None

    def show_notice(status=""):
        nonlocal last_notice
        active_receipt = "\n".join(
            f"Delivery unconfirmed: {reason}. No automatic retry.\nInput: {text}"
            for text, reason in unconfirmed.values()
        ) or receipt
        rendered = _display_value("\n".join(text for text in (status, active_receipt) if text))
        if rendered == last_notice:
            return False
        last_notice = rendered
        notice.setText(rendered)
        return True

    def set_footer(text):
        nonlocal last_footer
        if text == last_footer:
            return False
        last_footer = text
        screen.footer.setText(theme.fg("dim", text))
        return True

    if attach:
        from misaka.core.session_catalog import _object, owner_record
        from misaka.core.session_control import request
        from misaka.core.session_manager import readSessionHeader
        from misaka.modes.interactive.components.custom_editor import CustomEditor
        from misaka.modes.interactive.theme.theme import getEditorTheme

        read_owner = _object if catalog else owner_record
        initial = await asyncio.to_thread(read_owner, path)
        session_id = initial.get("id")
        if expect_session_id is not None and session_id != expect_session_id:
            raise ValueError("The selected owner no longer matches the original session.")
        if (not session_id or not initial.get("instance")
                or not initial.get("control") or initial.get("state") == "saved"):
            raise ValueError("This session has no live input endpoint; open its saved history instead.")
        saved_path = initial.get("path") if catalog else path
        if saved_path:
            header_id = (await asyncio.to_thread(readSessionHeader, str(saved_path))).get("id")
            if header_id and header_id != session_id:
                raise ValueError("The saved transcript no longer matches the original session.")
        pending_initial = initial
        screen.editor = CustomEditor(screen.ui, getEditorTheme(), keybindings)
        screen.editorContainer.addChild(screen.editor)
        screen.ui.setFocus(screen.editor)
        footer_text = "Original session · Enter sends/steers · /pause /resume · Ctrl+C/D detaches"

        async def submit(target, text, previous):
            nonlocal receipt
            try:
                operation = text.strip()[1:] if text.strip() in {"/pause", "/resume"} else "input"
                receipt = await request(target, operation, **({"text": text} if operation == "input" else {}))
                unconfirmed.pop(previous, None)
            except (OSError, ValueError, KeyError, TimeoutError) as error:
                unconfirmed[object()] = (text, str(error) or "owner timed out")
                receipt = ""
                if not screen.editor.getText():
                    screen.editor.setText(text)
            show_notice()
            screen.ui.requestRender()

        def send(text):
            if owner is None:
                if not screen.editor.getText():
                    screen.editor.setText(text)
                show_notice("Input was not sent. Reconnecting to the original session.")
                screen.ui.requestRender()
                return
            # A delayed input keeps the instance the user was viewing when they pressed Enter.
            # Only an explicit resend may clear a receipt that was already uncertain when Enter was pressed.
            previous = next((key for key, (sent, _) in unconfirmed.items() if sent == text), None)
            task = asyncio.create_task(submit(owner, text, previous))
            sending.add(task)
            task.add_done_callback(sending.discard)

        screen.editor.onSubmit = send
    screen.mount()

    def apply_read_only_header(info):
        nonlocal session_id
        screen.cwd = info.get("cwd") or str(path.parent)
        screen.settingsManager = SettingsManager.create(screen.cwd)
        initTheme(screen.settingsManager.getTheme())
        setCapabilityOverrides(screen.settingsManager.getTerminalCapabilityOverrides())
        screen.hideThinkingBlock = screen.settingsManager.getHideThinkingBlock()
        screen.outputPad = screen.settingsManager.getOutputPad()
        screen.updateEntries([])
        session_id = info["id"]
        header.setText(theme.fg("accent", f"Session {session_id}") + f"\n{screen.cwd}")

    async def poll_attached():
        nonlocal owner, pending_initial, cursor, stream_cursor, saved_path
        nonlocal recovery_hint, hint_checked, receipt, fallback_stamp
        if owner is not None:
            record = owner
        elif pending_initial is not None:
            record, pending_initial = pending_initial, None
        else:
            record = await asyncio.to_thread(read_owner, path)
        snapshot = await _attached_snapshot(record, session_id, cursor, stream_cursor)
        if owner is None:
            receipt = ""
        owner = record
        fallback_stamp = None
        recovery_hint = None
        hint_checked = False
        if catalog and record.get("path"):
            saved_path = record["path"]
        cursor = snapshot["cursor"]
        if snapshot["entries"] is not None:
            screen.updateEntries(snapshot["entries"])
        if snapshot["stream_cursor"] != stream_cursor:
            screen.updateStreaming(snapshot["streaming"])
            stream_cursor = snapshot["stream_cursor"]
        workflow = snapshot["workflow"]
        phase = (f" · research {workflow['run_phase']} ({workflow['run_status']})"
                 f" · depth {workflow['depth']} · node {workflow['node_phase']}" if workflow else "")
        state = "pause requested" if snapshot["paused"] else snapshot["state"]
        header.setText(f"{_display_value(owner.get('role', 'Session'))} · session {state}{phase}\n{snapshot['cwd']}")
        queued = snapshot["steering"] + snapshot["follow_up"]
        show_notice(snapshot["error"] or ("Queued for original session:\n" + "\n".join(queued) if queued else ""))
        set_footer(footer_text)
        screen.ui.requestRender()

    async def poll_read_only():
        nonlocal stamp, recovery_hint, next_hint_check, watch_recovery
        current = _path_stamp(path)
        changed = current != stamp or catalog
        if changed:
            if catalog:
                record = _display_value(json.loads(await asyncio.to_thread(path.read_text, encoding="utf-8")))
                if not isinstance(record, dict):
                    raise ValueError("Invalid session catalog record")
                state = (record.get("state") if processes.identity_is_alive(record.get("pid"), record.get("identity"))
                         else "ended")
                header.setText(f"{record.get('role')} · {record.get('kind')} · {state}")
                show_notice("Ephemeral session: message history is not saved.")
            else:
                info, entries = await asyncio.to_thread(read_session_snapshot, path)
                new_session = info["id"] != session_id
                if new_session or not watch_recovery:
                    hint, watch_recovery = await observe_session_file(path)
                    recovery_hint = _display_value(hint)
                    next_hint_check = monotonic() + 5
                if new_session:
                    apply_read_only_header(info)
                screen.updateEntries(entries)
                show_notice(recovery_hint or ("" if screen.chatContainer.children else "Waiting for saved messages…"))
            stamp = current
        if not catalog and watch_recovery and monotonic() >= next_hint_check:
            hint, watch_recovery = await observe_session_file(path)
            updated_hint = _display_value(hint)
            next_hint_check = monotonic() + 5
            if updated_hint != recovery_hint:
                recovery_hint = updated_hint
                show_notice(recovery_hint or ("" if screen.chatContainer.children else "Waiting for saved messages…"))
                changed = True
        return changed

    def on_input(data):
        if matchesKey(data, "ctrl+c") or matchesKey(data, "ctrl+d"):
            closed.set()
        elif keybindings.matches(data, "app.tools.expand"):
            screen.toggleToolOutputExpansion()
        elif keybindings.matches(data, "app.thinking.toggle"):
            screen.toggleThinkingBlockVisibility()
        else:
            return None
        return {"consume": True}

    unsubscribe = screen.ui.addInputListener(on_input)
    started = False
    try:
        while not closed.is_set():
            try:
                if attach:
                    await poll_attached()
                    if not started:
                        screen.ui.start()
                        started = True
                    try:
                        await asyncio.wait_for(closed.wait(), timeout=.5)
                    except TimeoutError:
                        pass
                    continue
                changed = await poll_read_only()
            except (OSError, ValueError, KeyError, TimeoutError) as error:
                stamp = None
                had_stream = stream_cursor is not None
                screen.updateStreaming(None)
                stream_cursor = None
                changed = had_stream or not started
                if attach:
                    disconnected = owner is not None
                    owner = cursor = None
                    receipt = ""
                    if saved_path and (disconnected or not hint_checked or monotonic() >= next_hint_check):
                        recovery_hint = await for_session_file(saved_path)
                        hint_checked = True
                        next_hint_check = monotonic() + 5
                    if set_footer(disconnected_footer) or disconnected:
                        changed = True
                    fallback_stamp, updated_entries = await _sync_disconnected_transcript(
                        screen, saved_path, session_id, fallback_stamp
                    )
                    if updated_entries:
                        changed = True
                unavailable = f"Session unavailable: {error}"
                if show_notice(f"{unavailable}\n{recovery_hint}" if recovery_hint else unavailable):
                    changed = True
            if changed:
                if not attach:
                    set_footer(footer_text)
                screen.ui.requestRender()
            if not started:
                screen.ui.start()
                started = True
            try:
                await asyncio.wait_for(closed.wait(), timeout=0.5)
            except TimeoutError:
                pass
    finally:
        unsubscribe()
        screen.updateStreaming(None)
        for task in sending:
            task.cancel()
        await asyncio.gather(*sending, return_exceptions=True)
        screen.ui.stop()
    return 0
