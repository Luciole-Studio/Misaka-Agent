"""A plan larger than one reply is submitted in several `misaka_research_assign` calls.

2026-09-23: the root plan turn wrote a plan longer than the reply's output cap, lost it to
truncation, and then shrank the plan to fit one call -- the tool replaced the record wholesale,
so it could not be split. An append call folds onto the recorded plan instead."""
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from misaka.core.platform import tasks
from misaka.core.research import commands, planner, runs
from misaka.core.research.prompting import RESEARCH_LO_ORCHESTRATION

ROSTER = [{"id": "10032"}, {"id": "10043"}]


def task(local_id, **fields):
    return {"local_id": local_id, "title": local_id, "question": "q", "rationale": "r",
            "deliverable": "findings.md", "assignee": "10032", "assignee_reason": "fits", **fields}


def first_plan():
    return {"status": "ready", "plan_markdown": "design", "tasks": [task("a")],
            "red_team": {"assignee": "10043", "reason": "critic"}}


def validate(value):
    return planner.validate_plan(value, ROSTER)


def test_virtual_output_names_preserve_dependencies_without_granting_access():
    drafted = {**first_plan(), "tasks": [
        {"assignee": "10032", "question": "Read", "@files": ["sources.md"],
         "deliverable": "nodes/root/cards/primary/check.md"},
        {"assignee": "10043", "question": "Review", "dependencies": ["primary"],
         "deliverable": "nodes/root/cards/audit/review.md"},
    ]}
    data = validate(commands.Plan.model_validate(drafted).model_dump())
    read, audit = data["tasks"]
    assert (read["local_id"], read["deliverable"]) == ("primary", "check.md")
    assert "local_work" not in read and "@files" not in read and "file_hints" not in read
    assert audit["local_id"] == "audit" and audit["dependencies"] == ["primary"]
    drafted["tasks"][0]["deliverable"] = "nodes/root/cards/primary/../../hidden.md"
    with pytest.raises(ValueError):
        validate(commands.Plan.model_validate(drafted).model_dump())


@pytest.fixture
def state(tmp_path, monkeypatch):
    con = tasks.connect(str(tmp_path / "board.db"))
    run = runs.create(con, workspace=str(tmp_path), question="fixture")
    root = runs.nodes(con, run["id"])[0]
    assert runs.acquire_driver(con, run["id"], "driver")
    runs.prepare_runner(con, "research_execution", root["id"])
    try:
        yield con, runs.get(con, run["id"]), runs.node(con, root["id"])
    finally:
        con.close()


def ctx(session_file):
    return SimpleNamespace(sessionManager=SimpleNamespace(sessionFile=session_file))


def test_merge_keeps_recorded_tasks_and_replaces_by_local_id():
    recorded = validate({**first_plan(), "tasks": [task("a"), task("b", title="old b")]})
    merged = commands.merge_plan(recorded, {"status": "ready", "plan_markdown": "", "tasks": [
        task("b", title="new b"), task("c")], "red_team": None, "reframed_question": ""})
    assert [t["local_id"] for t in merged["tasks"]] == ["a", "b", "c"]
    assert merged["tasks"][1]["title"] == "new b"
    assert merged["plan_markdown"] == "design"
    assert merged["red_team"]["assignee"] == "10043"
    replaced = commands.merge_plan(recorded, {"status": "ready", "plan_markdown": "v2", "tasks": [],
                                              "red_team": {"assignee": "10032", "reason": "swap"}})
    assert (replaced["plan_markdown"], replaced["red_team"]["assignee"]) == ("v2", "10032")


async def test_managed_dispatch_stops_only_after_last_short_batch(state, monkeypatch):
    from misaka.core.research.scope import RUN_ENV

    con, run, root = state
    monkeypatch.setenv(RUN_ENV, run["id"])
    tool = commands.tool(con, run, root, key="plan", name="misaka_research_assign", description="d",
                         model=commands.Plan, validate=validate, session_dir=run["workspace"], merge=commands.merge_plan)
    owner = ctx(str(Path(run["workspace"]) / "session.jsonl"))
    small = {"local_id": "one", "question": "Which year?", "assignee": "10032"}
    first = {**first_plan(), "tasks": [small], "more": True}
    result = await tool.execute("one", first, None, None, owner)
    assert not result["terminate"]
    assert runs.current_plan(con, run["id"], root["id"]) == (0, None)
    assert commands.pending_plan(con, run, root, "plan")["tool_call_id"] == "one"
    result = await tool.execute("two", {"status": "ready", "append": True,
                                "tasks": [{**small, "local_id": "two"}]}, None, None, owner)
    assert result["terminate"]
    saved = runs.action(con, run["id"], root["id"], "plan")["payload"]
    assert [t["local_id"] for t in saved["tasks"]] == ["one", "two"]
    assert saved["tasks"][0]["deliverable"] == "result.md"
    assert "more" not in saved
    assert commands.pending_plan(con, run, root, "plan") is None


async def test_interrupted_dispatch_resumes_without_publishing_partial_plan(state, monkeypatch):
    con, run, root = state
    directory = run["workspace"]
    owner = ctx(str(Path(directory) / "session.jsonl"))
    options = {"key": "plan", "name": "misaka_research_assign", "description": "d",
                   "model": commands.Plan, "validate": validate, "session_dir": directory, "merge": commands.merge_plan}
    tool = commands.tool(con, run, root, **options)
    await tool.execute("one", {**first_plan(), "more": True}, None, None, owner)
    bad = {"status": "ready", "append": True, "tasks": [task("b", dependencies=["unknown"])]}
    for call_id in ["two", "three"]:
        with pytest.raises(ValueError, match="unknown dependencies"):
            await tool.execute(call_id, bad, None, None, owner)
    assert runs.current_plan(con, run["id"], root["id"]) == (0, None)
    assert not runs.tasks(con, run["id"])

    reopened = tasks.connect(str(Path(directory) / "board.db"))
    try:
        pending = commands.pending_plan(reopened, run, root, "plan")
        assert pending["tool_call_id"] == "one"
        seen = {}
        def resume(worker, cfg, prompt, *, command, recorded, **kwargs):
            assert recorded() is None
            assert "append=true" in prompt and '"id": "a"' in prompt
            seen["tool"] = command
            return None, ""
        monkeypatch.setattr(planner, "commanded", resume)
        monkeypatch.setattr(planner, "lo_session_file", lambda *args: owner.sessionManager.sessionFile)
        planner._command(reopened, run, {}, None, root, "resume", **options)
        with pytest.raises(ValueError, match="append=true"):
            await seen["tool"].execute("four", first_plan(), None, None, owner)
        await seen["tool"].execute("five", {**bad, "tasks": [task("b", dependencies=["a"])]},
                                   None, None, owner)
        number, accepted = runs.current_plan(reopened, run["id"], root["id"])
        assert number == 1 and accepted["tool_call_id"] == "five"
        assert [t["local_id"] for t in accepted["payload"]["tasks"]] == ["a", "b"]
        assert commands.pending_plan(reopened, run, root, "plan") is None
    finally:
        reopened.close()


async def test_append_during_the_wait_folds_onto_the_recorded_plan(state):
    con, run, root = state
    runs.set_node(con, root["id"], status="awaiting_approval")
    session_file = str(Path(run["workspace"]) / "session.jsonl")
    runs.record_action(con, run, root, "plan", validate(first_plan()), session_file=session_file, tool_call_id="c1")
    runs.record_action(con, run, root, "start", {}, session_file=session_file, tool_call_id="s1")
    assign = next(t for t in commands.review_tools(con, run, root, validate=validate, session_file=session_file)
                  if t.name == "misaka_research_assign")
    result = await assign.execute("c2", {"status": "ready", "append": True, "tasks": [task("b", dependencies=["a"])]},
                                  None, None, ctx(session_file))
    recorded = runs.action(con, run["id"], root["id"], "plan")
    assert [t["local_id"] for t in recorded["payload"]["tasks"]] == ["a", "b"]
    assert recorded["payload"]["plan_markdown"] == "design"
    assert "append" not in recorded["payload"]
    assert recorded["tool_call_id"] == "c2"
    assert runs.action(con, run["id"], root["id"], "start") is None
    assert "Recorded 2 card(s) and 0 decision(s)." in result["content"][0]["text"]


async def test_append_is_validated_as_one_plan_and_a_bad_half_changes_nothing(state):
    con, run, root = state
    runs.set_node(con, root["id"], status="awaiting_approval")
    session_file = str(Path(run["workspace"]) / "session.jsonl")
    runs.record_action(con, run, root, "plan", validate(first_plan()), session_file=session_file, tool_call_id="c1")
    assign = next(t for t in commands.review_tools(con, run, root, validate=validate, session_file=session_file)
                  if t.name == "misaka_research_assign")
    with pytest.raises(ValueError, match="unknown dependencies"):
        await assign.execute("c2", {"status": "ready", "append": True, "tasks": [task("b", dependencies=["zz"])]},
                             None, None, ctx(session_file))
    recorded = runs.action(con, run["id"], root["id"], "plan")
    assert [t["local_id"] for t in recorded["payload"]["tasks"]] == ["a"]
    assert recorded["tool_call_id"] == "c1"


async def test_phase_tool_appends_within_the_planning_turn(state):
    con, run, root = state
    session_file = str(Path(run["workspace"]) / "session.jsonl")
    tool = commands.tool(con, run, root, key="plan", name="misaka_research_assign", description="d",
                         model=commands.Plan, validate=validate, session_dir=run["workspace"],
                         session_file=session_file, merge=commands.merge_plan)
    await tool.execute("c1", first_plan(), None, None, ctx(session_file))
    await tool.execute("c2", {"status": "ready", "append": True, "tasks": [task("b")]}, None, None, ctx(session_file))
    recorded = runs.action(con, run["id"], root["id"], "plan")
    assert [t["local_id"] for t in recorded["payload"]["tasks"]] == ["a", "b"]
    assert recorded["tool_call_id"] == "c2"
    runs.delete_action(con, run["id"], root["id"], "plan")
    await tool.execute("c3", {**first_plan(), "append": True}, None, None, ctx(session_file))
    assert runs.action(con, run["id"], root["id"], "plan")["payload"]["tasks"][0]["local_id"] == "a"


async def test_a_refused_call_says_that_nothing_was_recorded(state):
    """2026-09-27: after a refusal Last Order took her plan as accepted and sent an empty append."""
    con, run, root = state
    session_file = str(Path(run["workspace"]) / "session.jsonl")
    tool = commands.tool(con, run, root, key="plan", name="misaka_research_assign", description="d",
                         model=commands.Plan, validate=validate, session_dir=run["workspace"],
                         session_file=session_file, merge=commands.merge_plan)
    with pytest.raises(ValueError, match="Nothing from this call was recorded; send the corrected call in full"):
        await tool.execute("c1", {**first_plan(), "tasks": [task("a", deliverable="备忘录：说明")]},
                           None, None, ctx(session_file))
    assert runs.action(con, run["id"], root["id"], "plan") is None


def test_a_follow_up_round_keeps_the_first_plans_red_team():
    """2026-09-27: a follow-up plan without `red_team` was refused, though the red team is always
    the one the node's first plan named."""
    follow = {"status": "ready", "plan_markdown": "gap", "tasks": [task("b")]}
    with pytest.raises(ValueError, match="red team"):
        planner.validate_plan(follow, ROSTER)
    assert planner.validate_plan(follow, ROSTER, red_team_required=False)["red_team"] is None
    named = {**follow, "red_team": {"assignee": "10043", "reason": "r"}}
    assert planner.validate_plan(named, ROSTER, red_team_required=False)["red_team"] is None
    assert "leave\n`red_team` out" in planner.SYNTHESIS_FOLLOWUP and "no conclusion yet" in planner.SYNTHESIS_FOLLOWUP


async def test_an_accepted_follow_up_is_told_not_to_write_the_conclusion(state):
    con, run, root = state
    session_file = str(Path(run["workspace"]) / "session.jsonl")
    tool = commands.tool(con, run, root, key="plan:2", name="misaka_research_assign", description="d",
                         model=commands.Plan, validate=lambda value: planner.validate_plan(
                             value, ROSTER, red_team_required=False),
                         session_dir=run["workspace"], session_file=session_file, supersede=True,
                         reply=lambda _payload: "Accepted: round 2 is recorded. Do not write the conclusion now.")
    reply = await tool.execute("c1", {"status": "ready", "plan_markdown": "gap", "tasks": [task("b")]},
                               None, None, ctx(session_file))
    assert reply["content"][0]["text"] == "Accepted: round 2 is recorded. Do not write the conclusion now."


def test_an_append_without_a_design_is_still_refused_as_a_first_plan():
    with pytest.raises(ValueError, match="plan_markdown"):
        validate({"status": "ready", "tasks": [task("a")], "red_team": {"assignee": "10043", "reason": "r"}})


@pytest.mark.parametrize("mode", ["standard", "deep"])
def test_planning_dispatches_a_short_design_without_duplicate_assignments(state, monkeypatch, mode):
    con, existing, _ = state
    run = runs.create(con, workspace=existing["workspace"], question="Compare both accounts.",
                      limits={"mode": mode, "plan_approval": False})
    root = runs.nodes(con, run["id"])[0]
    monkeypatch.setattr(planner, "_roster", lambda cfg: ROSTER)
    call = Mock(return_value=({"payload": {}, "session_file": "fixture.jsonl"}, ""))
    monkeypatch.setattr(planner, "_command", call)
    planner.plan(run, {}, object(), root, con=con)
    prompt = " ".join(call.call_args.args[5].split())
    tool = call.call_args.kwargs
    schema = tool["model"].model_json_schema()["properties"]
    combined = " ".join((RESEARCH_LO_ORCHESTRATION, prompt, schema["append"]["description"]))
    assert tool["name"] == "misaka_research_assign"
    assert "short paragraph" in prompt and "Group related checks" in prompt
    assert "independent first readings" in prompt and "budget" in prompt
    assert "coverage table" not in combined and "each gets its own card" not in combined
    assert "every major or minor question" not in combined and "never shrink" not in combined
    assert "reframed_question" in prompt and planner.PLAN_AUTOMATIC.strip() in call.call_args.args[5]
    assert ("divergence review" in prompt) == (mode == "deep")
    card = task("a", question="Where do the accounts differ?")
    del card["title"], card["local_id"]
    payload = {"status": "ready", "plan_markdown": "Compare the accounts in context.", "tasks": [card]}
    if mode == "deep":
        payload["red_team"] = {"assignee": "10043", "reason": "Check claims and alternative readings."}
    accepted = tool["validate"](tool["model"].model_validate(payload).model_dump())
    assert len(accepted["tasks"]) == 1 and accepted["tasks"][0]["local_id"]
    assert accepted["tasks"][0]["title"] == card["question"]
    assert bool(accepted["red_team"]) == (mode == "deep")


def test_oversized_dispatch_keeps_coverage_and_appends_only_remaining_tasks():
    assert "`append: true`" in planner.ROOT_CONTRACT
    assert "`append: true`" in planner.PLAN_WAITS
    assert "only paces dispatch" in RESEARCH_LO_ORCHESTRATION
    nudge = planner.output_limit_nudge("misaka_research_assign")
    assert "`append: true`" in nudge and "do not redo it" in nudge
    assert "short" in nudge and "plan_markdown" in nudge and "remaining" in nudge
    assert "append" not in planner.output_limit_nudge("misaka_research_investigate")


def test_an_accepted_plan_is_told_what_was_recorded_and_a_fork_left_in_prose():
    """2026-09-27: the root's plan_markdown described a methodological fork but the call recorded
    decisions=[]; the reply said only "queued", so nothing opened and nobody noticed."""
    none = {"tasks": [{"local_id": "a"}], "decisions": []}
    assert "a fork described" not in commands.plan_receipt(none, forks=False)
    told = commands.plan_receipt(none, forks=True)
    assert "Recorded 1 card(s) and 0 decision(s)." in told and "opens nothing" in told and "append=true" in told
    assert "opens nothing" not in commands.plan_receipt({"tasks": [], "decisions": [{}]}, forks=True)



def test_managed_deep_plan_defaults_are_authorized_and_preserve_clarification(monkeypatch, tmp_path):
    from misaka.core.research import commands, modes, planner, scope

    monkeypatch.setenv(scope.RUN_ENV, "run")
    monkeypatch.setattr(modes, "is_standard", lambda r: False)
    run = {"id": "run", "workspace": str(tmp_path)}
    plan = commands.Plan.model_validate({
        "plan_markdown": "比较口径。",
        "tasks": [{"question": "比较样本。", "assignee": "a"}],
    }).model_dump()
    result = planner.validate_assignment(run, plan, ["a", "b"], round=1, root=True)
    assert result["status"] == "ready" and result["red_team"]["assignee"] == "b"
    assert commands.Plan(plan_markdown="核对", clarifying_questions=["采用哪一版？"]).status == "clarify"
    with pytest.raises(ValueError):
        planner.validate_assignment(run, dict(plan, red_team={"assignee": "c"}), ["a", "b"], round=1)
