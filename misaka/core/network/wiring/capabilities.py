"""One role-scoped routing catalog in the system prompt, not task prose."""
import json
from contextlib import contextmanager

from misaka.config.product import ProfilePermissionError
from misaka.core.network import profile_summary
from misaka.core.network.roster import (
    coordinator_profile,
    read_catalog_profile,
    routing_catalog,
)
from misaka.core.platform import owners, prompt_guard
from misaka.core.platform.vocabulary import DRIVER_OWNED_TOOLS
from misaka.utils.values import read_field

WORKFLOW_TOOLS_ENTRY = "workflow-tools"


class SisterCapabilitiesPart:
    def __init__(self, workspace, catalog=None, *, workflow_context=False, sister_id=None):
        self.tools = []
        self.commands = []
        self.workspace = workspace
        self.sister_id = sister_id
        self.catalog = catalog
        self._frozen = {}
        self.workflow_context = workflow_context
        self.session = None

    def attach(self, session):
        self.session = session

    def _taken_tools(self):
        """What the branch's last entry says the workflow took off and has not given back."""
        entries = [entry for entry in self.session.sessionManager.getBranch()
                   if read_field(entry, "type") == "custom" and read_field(entry, "customType") == WORKFLOW_TOOLS_ENTRY]
        return list(read_field(read_field(entries[-1], "data"), "tools")) if entries else []

    def _settle_tools(self):
        """Last Order's board tools follow the workflow, the way pi's plan mode handles its tools: the
        owner of the mode takes them off with ``setActiveTools``, records what it took, and gives back
        that and no more. A resume finds the record, and ``/tree`` puts the branch's own record in force.
        Not at a run's start: a loadout set there rebuilds the options the run's sections are going into."""
        if self.session is None:
            return
        taken, active = self._taken_tools(), self.session.getActiveToolNames()
        if self.workflow_context:
            found = [name for name in active if name in DRIVER_OWNED_TOOLS]
            if found:
                self.session.setActiveToolsByName([name for name in active if name not in DRIVER_OWNED_TOOLS])
                if set(found) - set(taken):
                    self.session.sessionManager.appendCustomEntry(WORKFLOW_TOOLS_ENTRY, {"tools": [*taken, *found]})
        elif taken:
            self.session.setActiveToolsByName([*active, *taken])
            left = [name for name in taken if name not in self.session.getActiveToolNames()]
            if left != taken and self.session.recordLoadout():
                self.session.sessionManager.appendCustomEntry(WORKFLOW_TOOLS_ENTRY, {"tools": left})

    async def session_start(self, event, ctx):
        self._settle_tools()

    async def session_tree(self, event, ctx):
        self._settle_tools()

    async def tool_call(self, event, ctx):
        if (self.workflow_context and self.sister_id is None
                and event["toolName"] in DRIVER_OWNED_TOOLS):
            return {"block": True, "reason": "The workflow's driver owns these cards; use the current phase's tools."}

    @contextmanager
    def snapshot(self, catalog=None):
        """Publish the workflow's context and, when supplied, the validator's exact catalog."""
        previous = self.catalog, self.workflow_context, self._frozen
        self._frozen = {}
        if catalog is not None:
            self.catalog = catalog
        self.workflow_context = True
        try:
            if not previous[1]:
                self._settle_tools()
            yield
        finally:
            self.catalog, self.workflow_context, self._frozen = previous
            if not previous[1]:
                self._settle_tools()

    async def session_shutdown(self, event, ctx):
        await profile_summary.cancel_refreshes(profile_summary.owner_id(ctx))
        self._frozen.clear()

    def _phase_catalog(self, owner):
        # Preserve the phase's routing decision across tool turns. Revalidate
        # read permissions and opt-outs before reusing any frozen card.
        from misaka.config import sisters
        visible = []
        roots = {}
        for entry in self.catalog:
            sid, root = entry["id"], entry.get("profile_root")
            if not root:
                visible.append(coordinator_profile(entry))
                continue
            if root not in roots:
                roots[root] = sisters(root)
            if sid not in roots[root]:
                self._frozen.pop(sid, None)
                continue
            current, errors, _ = read_catalog_profile(sid, root)
            if any(error != "missing" for error in errors.values()) or (
                "DESCRIBE.md" in errors and (entry.get("description") or entry.get("profile"))
            ):
                self._frozen.pop(sid, None)
                continue
            permitted = current["shares_soul"] and "SOUL.md" not in errors
            if sid in self._frozen and self._frozen[sid][0] and not permitted:
                self._frozen.pop(sid)
            if sid not in self._frozen:
                snapshot = entry
                if entry.get("shares_soul") and not permitted:
                    snapshot = current
                fresh = current["profile_fingerprint"] == snapshot.get("profile_fingerprint")
                self._frozen[sid] = (
                    bool(snapshot.get("shares_soul")),
                    coordinator_profile(snapshot, allow_background=fresh and owner is not None, owner=owner),
                )
            visible.append(self._frozen[sid][1])
        return visible

    async def before_agent_start(self, event, ctx):
        sections = event["systemPromptOptions"]["sections"]
        context = []
        if self.workflow_context:
            for owner in owners.registered():
                common = owner.system_context(self.session, self.session.getActiveToolNames(),
                                              "\n\n".join([event["systemPrompt"].rstrip(), *context]), self.sister_id)
                if common:
                    context.append(common)
        if context:
            sections["workflow"] = "\n\n".join(context)
        else:
            sections.pop("workflow", None)
        sections["sister_capabilities"] = self.sister_capabilities(profile_summary.owner_id(ctx))

    def sister_capabilities(self, owner=None):
        """Render the current sharing scope. Only a run start can enqueue new background work."""
        try:
            if self.catalog is not None:
                compact = self._phase_catalog(owner)
            else:
                compact = routing_catalog(owner=owner) if owner and not self.workflow_context else routing_catalog()
        except ProfilePermissionError:
            return "The Sister catalog is unavailable: permission denied listing profiles."
        if self.sister_id is not None:
            compact = [entry for entry in compact if entry["id"] != self.sister_id]
        view_tool = self.session is not None and "misaka_sister_view" in self.session.getActiveToolNames()
        return (
            "## Sister capability profiles\n"
            "Choose collaborators by fit. `summary` is an automatically maintained routing card for quick delegation only. "
            + ("Whenever assignment is uncertain, or the user asks you to inspect, evaluate, or verify edits to a Sister's "
               "`DESCRIBE.md` or `SOUL.md`, always call `misaka_sister_view` to read her current files from the registered "
               "profile directory — never guess from the summary and never read same-named files from the workspace. "
               if view_tool else "")
            + "Query live task state separately; this catalog is not a busy/idle report.\n"
            + prompt_guard.untrusted("sister-capabilities", json.dumps(compact, ensure_ascii=False)))


ROLES = {"last_order", "sisters"}
SESSION_KINDS = {"foreground", "dm", "card", "beast", "bare"}


def part(spec):
    from misaka.core.wiring import role_key
    is_lo = role_key(spec) == "last_order"
    if (is_lo and spec.kind not in {"foreground", "dm", "bare"}) or (not is_lo and spec.kind == "bare"):
        return None
    return SisterCapabilitiesPart(
        spec.workspace, spec.sister_catalog, workflow_context=spec.workflow_context,
        sister_id=None if is_lo else spec.role.rsplit("/", 1)[-1],
    )
