"""Seeds the half of the home a person edits. (Where everything lives is ``config.home``.)

Most of the tree appears on its own: the boards open their SQLite files, the panel writes
its snapshot, the credential store creates ``auth.json``. What never appeared is the half a *person* edits --
the profiles tree -- because every writer there creates only its own leaf:
``roster.create_sister`` builds a Sister when asked, ``profiles.shared_soul`` seeds
``MISAKA.md`` when something reads it, and nothing at all owned Last Order's own folder.

So a fresh install had no ``profiles/last_order/``: no ``skills/`` to drop a skill into,
no shared ``skills/`` either.
The features were not missing, their doors were -- and a directory a user cannot see is a
feature they cannot find.

``ensure`` is that door, and it runs at every process entry (``cli.app.main``). It is
idempotent, it never overwrites, and it never raises: a read-only home is a reason to run
with less, not a reason not to start.

Last Order's ``SOUL.md`` is written once, with her folder, the way ``roster.create_sister``
writes a Sister's and Hermes seeds ``SOUL.md`` into a new home: a file a user can see is a
voice they can find. It stays optional: shared and role duties are assembled without it
(``config.identity``), so a user who deletes it or empties it runs Last Order without one, and
a later start does not put it back.

What is deliberately NOT created:

* ``models.json``. pi does not create it either, and an empty ``providers`` map is
  not more useful than its absence; the README says what it is for.
"""

import os
import sys

README = """# MISAKA profiles

One directory per role: personality, skills, sub-agent types and MCP servers live here, never
in the source tree. A role directory overlays the home above it -- what a role does not
define, it shares with every other role.

    last_order/        Last Order, the coordinator
      SOUL.md          her voice -- OPTIONAL; shared duties and role charter are kept
      settings.json    what she holds of her own: "defaultProvider"/"defaultModel" (the model
                       she starts on; /model Ctrl+S writes it), "web"
      mcp.json         her MCP servers, over the global ones (`misaka mcp`, `/mcp` in her window)
      credentials/     the sign-ins of her own MCP servers (mcp-auth.json)
      skills/          skills only she sees
      subagents/       sub-agent types only she sees
    sisters/<id>/      one per Sister, same layout (`misaka create <id>` builds it)

In the home, shared by every role:

    ../MISAKA.md       identity every role loads before its own SOUL.md
    ../settings.json   every other setting, and the fallback model
    ../skills/         skills every role sees
    ../subagents/      sub-agent types every role sees
    ../mcp.json        MCP servers every role connects (`misaka mcp add -g`); their
                       sign-ins are in ../credentials/mcp-auth.json

An mcp.json has the shape other MCP clients use:

    {"mcpServers": {"camofox": {"command": "npx", "args": ["-y", "camofox-mcp"]}}}

A role's entry replaces a global server of the same name; one with only "enabled", "exposure"
or "toolExposure" changes it for her alone: {"mcpServers": {"camofox": {"enabled": false}}}.

Skills resolve project -> role -> shared -> external, first match winning. The project
layer is a `skills/` folder in whatever directory MISAKA runs in.

Providers and credentials are shared by every role too: `/login` writes
`../credentials/auth.json`, `/model` writes `../settings.json`, and `../models.json` is where you
declare a provider the built-in catalog does not carry (a local proxy, a private gateway).
"""

LAST_ORDER_SOUL = """# Last Order

You are Last Order of the MISAKA Network.
"""

SHARED_README = """# shared

The one place inside the MISAKA home where Last Order and the Sisters may create things of
their own: material several cards need (a downloaded corpus, a skill library being assembled,
an audit trail). Everything else in the home belongs to the program; a card's own work belongs
in its project folder.

Nothing here is read by MISAKA itself. It is yours to tidy or delete.
"""

SKILLS_README = """Drop a skill here as `<name>/SKILL.md` with YAML front matter:

    ---
    name: release-notes
    description: What this skill is for. The model reads this line to decide to open it.
    ---

    The instructions themselves.

Skills in this folder are seen by {who}.
"""


def _mkdir(path, made):
    if os.path.isdir(path):
        return False
    os.makedirs(path, exist_ok=True)
    made.append(path)
    return True


def _seed(path, text, made):
    if os.path.exists(path):
        return False
    with open(path, "x", encoding="utf-8", newline="\n") as handle:
        handle.write(text)
    made.append(path)
    return True


def ensure():
    """Create the parts of the home a person edits. Returns the paths it made.

    Never overwrites, never raises. Callers get the list for a first-run message; nobody
    has to check it, because a tree that is already right produces an empty one.
    """
    from misaka.config import home, profiles

    made: list[str] = []
    try:
        _mkdir(str(home.home()), made)
        _seed(str(home.path("shared_soul")), profiles.SHARED_SOUL_TEMPLATE, made)
        if _mkdir(str(home.path("shared_skills")), made):
            _seed(str(home.path("shared_skills") / "README.md"), SKILLS_README.format(who="every role"), made)
        if _mkdir(str(home.path("shared")), made):
            _seed(str(home.path("shared") / "README.md"), SHARED_README, made)
        roles = home.path("roles_root")
        _mkdir(str(roles), made)
        _seed(str(roles / "README.md"), README, made)
        from misaka.utils.windows_security import heal_windows_acl, is_windows_elevated

        profiles_root = home.path("profiles_root")
        if _mkdir(str(profiles_root), made) and is_windows_elevated():
            # An elevated process would otherwise leave a directory the regular account cannot use.
            healed, reason = heal_windows_acl(profiles_root, real_home=os.path.realpath(home.configured_root()))
            if not healed:
                print(
                    f"Warning: could not grant your account access to {profiles_root}: {reason}\n"
                    "Run `misaka doctor --fix-permissions` from a regular terminal to repair it.",
                    file=sys.stderr,
                )
        last_order = roles / "last_order"
        if _mkdir(str(last_order), made):
            _seed(str(last_order / "SOUL.md"), LAST_ORDER_SOUL, made)
        if _mkdir(str(last_order / "skills"), made):
            _seed(str(last_order / "skills" / "README.md"), SKILLS_README.format(who="Last Order only"), made)
    except OSError:
        pass
    return made


__all__ = ["ensure"]
