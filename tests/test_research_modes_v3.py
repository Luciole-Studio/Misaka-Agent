"""Research modes are chosen at user ingress and preserved across the whole workflow."""

import json
from contextlib import closing
from pathlib import Path
from unittest.mock import Mock

import pytest
from test_research_node_routine import _expand, _script, lab  # noqa: F401

from misaka.cli import app
from misaka.core.platform import cards, repo, tasks
from misaka.core.research import planner, runs
from misaka.core.research.wiring import research

# ruff: noqa: F811 - lab is a fixture.


@pytest.fixture
def board(tmp_path, monkeypatch):
    monkeypatch.setattr(repo, "enabled", lambda *_: False)
    with closing(tasks.connect(str(tmp_path / "board.db"))) as con:
        runs.init(con)
        yield con


@pytest.mark.parametrize(
    "flags,expected",
    [
        ("", "standard"),
        ("--diagnostics ", "standard"),
        ("--mode deep ", "deep"),
        ("--depth 0 ", "deep"),
        ("--max-nodes 2 ", "deep"),
        ("--mode=standard ", "standard"),
        ("--sister-parallel 3 ", "standard"),
        ("--mode standard --followups 0 ", "standard"),
    ],
)
def test_user_modes_survive_their_command(flags, expected, monkeypatch):
    monkeypatch.setattr(research, "_cfg", dict)
    spec = research.parse_command(flags + "Study the guards")
    assert spec["question"] == "Study the guards"
    assert spec["limits"]["mode"] == expected
    if expected == "standard":
        assert spec["limits"]["max_depth"] == 0
        assert spec["limits"]["max_nodes"] == 1
        assert spec["limits"]["max_followups"] <= 1


@pytest.mark.parametrize(
    "flags",
    [
        "--mode light",
        "--mode deep --mode standard",
        "--mode standard --depth 2",
        "--mode standard --max-nodes 2",
        "--mode standard --followups 2",
        "--mode standard --parallel 3",
        "--mode standard --revisions 2",
    ],
)
def test_explicit_standard_refuses_unexpected_cost(flags):
    with pytest.raises(ValueError):
        research.parse_command(flags + " What's the answer?")


def test_cli_modes_and_settings(board, tmp_path, monkeypatch):
    from misaka.core.research import workflow

    cfg = {"db": "fixture", "research_plan_approval": False}
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(app, "current_config", lambda: cfg)
    monkeypatch.setattr(app.db, "connect", lambda *a: board)
    monkeypatch.setattr(planner, "sister_catalog", lambda *a: [{"id": "10032"}])
    monkeypatch.setattr(cards, "init_project", Mock())
    history = []

    async def drive(con, cfg, spawner, **kwargs):
        history.append(runs.limits(runs.get(con, kwargs["run_id"])))
        return {"reason": "waiting_input"}

    monkeypatch.setattr(workflow, "run", drive)
    parser = app._parser()
    for args in ([], ["--mode", "deep"], ["--max-nodes", "20"]):
        app._cmd_research(parser.parse_args(["research", *args, "Question"]))
    cfg["research_mode"] = "deep"
    app._cmd_research(parser.parse_args(["research", "Question"]))
    app._cmd_research(parser.parse_args(["research", "--mode", "standard", "Question"]))
    assert [x["mode"] for x in history] == ["standard", "deep", "deep", "deep", "standard"]
    assert all(x["plan_approval"] is False for x in history)
    assert history[0]["max_nodes"] == 1 and history[1]["max_nodes"] == 30
    assert history[2]["max_nodes"] == 20


def test_mode_persists_without_migrating_legacy_runs(board, tmp_path):
    from misaka.core.research import modes

    run = runs.create(board, workspace=tmp_path, question="Check", limits={"mode": "standard"})
    assert modes.is_standard(run)
    with pytest.raises(ValueError):
        runs.update_limits(board, run["id"], {"max_nodes": 12})
    old = '{"max_depth":0,"max_nodes":1}'
    board.execute("UPDATE research_runs SET limits_json=? WHERE id=?", (old, run["id"]))
    restored = runs.get(board, run["id"])
    assert not modes.is_standard(restored)
    assert restored["limits_json"] == old
    assert runs.summary(board, run["id"])["mode"] == "deep"
    assert runs.summary(board, run["id"])["quality"] == "unchecked"


@pytest.mark.parametrize(
    "text,trigger",
    [
        ("Two reports list 20 and 24 students. The increase is 4.", False),
        ("全县增加 50 人，同比上升 5%。", False),
        ("关键数据来自 OCR，负号无法辨认。", True),
        ("Using multiple regression to identify the causal effect", True),
        ("公开样本复算与表中数值不一致，原结论需要修订。", True),
        ("该结论依赖双重差分识别，存在相反证据。", True),
        ("两版文献混用，核心证据相互矛盾。", True),
    ],
)
def test_risk_pairs(board, tmp_path, text, trigger):
    from misaka.core.research import modes

    run = runs.create(board, workspace=tmp_path, question="核实材料", limits={"mode": "standard"})
    assert bool(modes.review_risks(board, run, text)) is trigger


def _standard(lab):
    con = lab.con
    con.execute(
        "UPDATE research_runs SET limits_json=? WHERE id=?",
        (
            json.dumps(runs.normalize_limits({"mode": "standard", "max_followups": 0, "plan_approval": False})),
            lab.run["id"],
        ),
    )
    lab.run = runs.get(con, lab.run["id"])


async def test_standard_node_never_opens_review_or_divergence_automatically(lab):
    _standard(lab)
    calls = _script(lab, reviews={}, alternatives=[], dispositions=None, decide=None)
    result = await _expand(lab)
    assert result == "closed" and calls == [None]
    assert [t["research_kind"] for t in runs.tasks(lab.con, lab.run["id"])] == ["research"]
    assert (Path(lab.tmp) / "nodes" / lab.root["id"] / "synthesis.md").is_file()


def test_human_decision_parser_only_accepts_a_bound_request():
    assert research.parse_command("choose r_abc u_0123 finish") == {
        "action": "choose",
        "run_id": "r_abc",
        "request_id": "u_0123",
        "choice": "finish",
    }
    assert research.parse_command("choose among explanations")["action"] == "activate"
    with pytest.raises(ValueError):
        research.parse_command("choose r_abc deep")


def _assessment():
    return {
        "conflict": "Two sources disagree on employment",
        "impact": "The sign of the main estimate changes.",
        "checked": "Definitions and two calculations checked, but samples differ.",
        "requires_branch": "A comparison with administrative records is needed.",
        "paths": ["Reconstruct the sample", "Test the counterfactual"],
    }


async def _await_upgrade(lab):
    from misaka.core.research import modes

    _standard(lab)
    _script(lab, reviews={}, alternatives=[], dispositions=None, decide=None)
    runs.record_action(
        lab.con,
        lab.run,
        lab.root,
        modes.assessment_key(1),
        {"risks": ["conflict"], "dispute": _assessment()},
        session_file=lab.run["root_session"],
        tool_call_id="fixture",
    )
    result = await _expand(lab)
    assert result["reason"] == "waiting_input"
    request = modes.pending(lab.con, lab.run)
    assert request["request_id"] in result["questions"][0]
    assert request["paths"] == _assessment()["paths"]
    return request


@pytest.mark.parametrize("answer", ["deep", "finish"])
async def test_only_bound_choice_consumes_upgrade_once(lab, answer):
    from misaka.core.research import modes

    request = await _await_upgrade(lab)
    con, rid = lab.con, lab.run["id"]
    ticket = request["request_id"]
    run = runs.get(con, rid)
    assert run["status"] == "waiting_input"
    with pytest.raises(ValueError):
        runs.resume(con, rid, driver_lock=run["driver_lock"], clarification="deep")
    with pytest.raises(ValueError):
        modes.choose(con, run, "u_stale", answer)
    with pytest.raises(ValueError):
        modes.choose(con, {**run, "driver_lock": "lost"}, ticket, answer)
    assert modes.pending(con, run)["request_id"] == ticket
    before = [t["id"] for t in runs.tasks(con, rid)]
    modes.choose(con, run, ticket, answer)
    with pytest.raises(ValueError):
        modes.choose(con, runs.get(con, rid), ticket, answer)
    result = runs.get(con, rid)
    assert modes.pending(con, result) is None
    assert modes.decision(con, result)["choice"] == answer
    assert runs.limits(result)["mode"] == ("deep" if answer == "deep" else "standard")
    assert runs.limits(result)["plan_approval"] is False
    assert [t["id"] for t in runs.tasks(con, rid)] == before
    if answer == "deep":
        assert len(runs.pending_options(con, rid)) == 2
        assert runs.limits(result)["max_depth"] == 3
        assert runs.limits(result)["max_nodes"] == 30
    else:
        assert not runs.pending_options(con, rid)
        lab.run = result
        assert await _expand(lab) == "closed"


async def test_pending_choice_rechecks_plan_and_evidence(lab):
    from misaka.core.research import modes

    request = await _await_upgrade(lab)
    run = runs.get(lab.con, lab.run["id"])
    (Path(lab.tmp) / "nodes" / lab.root["id"] / "synthesis.md").write_text("a newer source", encoding="utf8")
    with pytest.raises(ValueError):
        modes.choose(lab.con, run, request["request_id"], "deep")
    assert modes.is_standard(runs.get(lab.con, run["id"]))
    assert not runs.pending_options(lab.con, run["id"])


def test_declared_dispute_requires_all_three_reasons():
    from misaka.core.research import modes

    for key in ("impact", "checked", "requires_branch", "paths"):
        raw = _assessment()
        raw.pop(key)
        with pytest.raises(ValueError):
            modes.Assessment.model_validate({"dispute": raw})


def test_standard_plan_has_one_to_three_cards_and_one_follow_up():
    import inspect

    from misaka.core.research import modes

    assert "round" in inspect.signature(modes.check_scope).parameters
    for n in (1, 2, 3):
        modes.check_scope({"limits_json": '{"mode":"standard"}'}, [{}] * n, round=1)
    for count, turn in ((4, 1), (2, 2), (1, 3)):
        with pytest.raises(ValueError):
            modes.check_scope({"limits_json": '{"mode":"standard"}'}, [{}] * count, round=turn)


def test_historical_quality_can_be_reported_without_new_checks(board, tmp_path):
    from misaka.core.research import modes

    run = runs.create(board, workspace=tmp_path, question="Archive", limits={"mode": "deep"})
    artifact, _ = runs.write_text(
        board, run["id"], "final", "Report", "final/result.md", "Answer", metadata={"quality": "limited"}
    )
    runs.set_state(board, run["id"], status="done", phase="done", final_artifact=artifact)
    assert modes.quality(board, runs.get(board, run["id"])) == "limited"


@pytest.mark.parametrize("answer", ["deep", "finish", "ordinary", "finish-unavailable", "finish-deferred"])
def test_native_cli_persists_one_core_dispute_without_implicit_resume(tmp_path, monkeypatch, answer):
    """Exercise a real plan, a native Sister's deliverable and a restarted CLI over loopback only."""
    import subprocess

    from misaka.config import home
    from misaka.core.research import modes
    from tests import test_research_process_recovery as cli
    from tests.http_capture import captureServer

    project = tmp_path / "project"
    project.mkdir()
    isolated = tmp_path / "home"
    isolated.mkdir()
    monkeypatch.setenv("MISAKA_HOME", str(isolated))
    python, env = cli._interpreter()
    env = {k: v for k, v in env.items() if not k.endswith(("_API_KEY", "_BASE_URL")) and k != "MISAKA_NET_PANE"}
    env.update(
        PYTHONDONTWRITEBYTECODE="1",
        PYTHONUTF8="1",
        NO_PROXY="127.0.0.1",
        MISAKA_OFFLINE="1",
        GIT_CEILING_DIRECTORIES=str(tmp_path),
    )
    seen = []
    deep_run = []
    candidate = (
        "The two records use the same employment definition. See sources/survey.txt#L1-L2."
        if answer == "ordinary"
        else "Sources disagree on the direction of employment. The records cover different samples."
    )

    if answer == "finish-deferred":
        candidate += " 是否沿这条独立支线深入，由你决定。"

    def respond(request):
        available = {item["function"]["name"] for item in request.body.get("tools") or ()}
        results = {m["tool_call_id"]: m["content"] for m in request.body["messages"] if m["role"] == "tool"}
        seen.append((sorted(t for t in available if t.startswith("misaka_research")), results))
        if deep_run:
            with closing(tasks.connect(str(home.path("db")))) as con:
                runs.request_stop(con, deep_run[0])
            return cli._reply({"content": "Stopped."}, "stop")
        if len(seen) > 18:
            return cli.Reply(status=400)

        def call(name, tag, **args):
            return cli._reply({"tool_calls": [cli._tool_call(name, tag, **args)]}, "tool_calls")

        if "misaka_research_assess" in available:
            if answer == "finish-deferred" and "misaka_research_report" in available:
                return call("misaka_research_report", "candidate", base_version=0, markdown=candidate, final=True)
            if answer != "ordinary" and "risk" not in results:
                return call("misaka_research_assess", "risk", risks=["conflict"], dispute=_assessment())
            if "candidate" not in results:
                return call("misaka_research_report", "candidate", base_version=0, markdown=candidate, final=True)
        elif "misaka_research_assign" in available:
            if "plan" not in results:
                return call(
                    "misaka_research_assign",
                    "plan",
                    status="ready",
                    plan_markdown="Check two measures of employment.",
                    tasks=[
                        {
                            "local_id": "compare",
                            "title": "Compare definitions",
                            "question": "Are the measures comparable?",
                            "rationale": "Employment definitions may differ.",
                            "deliverable": "evidence.md\nMeasures and limits",
                            "assignee": "10032",
                            "assignee_reason": "Compare two records.",
                        }
                    ],
                )
        elif "misaka_card_complete" in available:
            if b"critique.md" in request.raw:
                if "check" not in results:
                    return call("misaka_card_note", "check", text="The limitation is justified.", issues=[])
                if "feedback" not in results:
                    with closing(tasks.connect(str(home.path("db")))) as local:
                        row = local.execute(
                            "SELECT output_dir FROM tasks WHERE title='Red team · final report'"
                        ).fetchone()
                    return call(
                        "write",
                        "feedback",
                        path=str(Path(row[0], "critique.md")),
                        content="The records differ in coverage.",
                    )
                if "reviewed" not in results:
                    return call("misaka_card_complete", "reviewed", summary="Scope checked.")
                if "check the file you wrote" in str(results["reviewed"]) and "confirmed" not in results:
                    return call("misaka_card_complete", "confirmed", summary="Scope checked.")
            elif "evidence" not in results:
                return call("misaka_research_report", "evidence", base_version=0, markdown=candidate, final=True)
            elif "done" not in results:
                return call("misaka_card_complete", "done", summary="Compared employment definitions.")
        elif "misaka_research_report" in available and "judgement" not in results:
            return call(
                "misaka_research_report",
                "judgement",
                base_version=0,
                markdown=candidate,
                resolutions=[],
                final=True,
            )
        return cli._reply({"content": "Recorded."}, "stop")

    def launch(*args):
        result = subprocess.run(
            [python, "-B", "-m", "misaka", "research", *args],
            cwd=project,
            env=env,
            stdin=subprocess.DEVNULL,
            capture_output=True,
            encoding="utf8",
            timeout=110,
            check=False,
        )
        assert result.returncode == 0, (result.stdout, result.stderr, seen[-3:])
        return result.stdout

    with captureServer(respond) as server:
        cli._json(
            home.path("models"),
            {
                "providers": {
                    "test-recovery": {
                        "baseUrl": server.baseUrl + "/v1",
                        "api": "openai-completions",
                        "apiKey": "local-fixture",
                        "models": [{"id": "card-fixture", "contextWindow": 64000, "maxTokens": 2048}],
                    }
                }
            },
        )
        cli._json(
            home.path("settings"),
            {
                "defaultProvider": "test-recovery",
                "defaultModel": "card-fixture",
                "defaultThinkingLevel": "off",
                "extensions": ["-builtin:mcp", "-builtin:misaka_lcm"],
                "research": {"plan_approval": False, "token_cap": 500000},
            },
        )
        for sister in ("10032",) if answer == "finish-unavailable" else ("10032", "10033"):
            directory = home.path("profiles_root") / sister
            directory.mkdir(parents=True)
            (directory / "SOUL.md").write_text("Fixture Sister\n", encoding="utf-8")
        (project / "sources").mkdir()
        (project / "sources" / "survey.txt").write_text(
            "Full-time equivalent\nFull-time equivalent\n", encoding="utf8"
        )
        text = launch("Compare the employment measures.")
        assert ("done" if answer == "ordinary" else "waiting_input") in text, (text, seen[-3:])
        with closing(tasks.connect(str(home.path("db")))) as con:
            (rid,) = con.execute("SELECT id FROM research_runs").fetchone()
            saved = runs.get(con, rid)
            assert modes.is_standard(saved)
            request = modes.pending(con, saved)
            if answer == "ordinary":
                assert not request
                assert saved["status"] == "done", (text, seen[-2:])
                assert [row["research_kind"] for row in runs.tasks(con, rid)] == ["research"]
                assert len(runs.nodes(con, rid)) == 1 and not runs.artifacts(con, rid, kind="survey")
                assert modes.quality(con, saved) == "verified"
                verified = json.loads(launch("verify", rid, "--json"))
                assert verified["quality"] == "verified" and verified["sources"][0]["sha256"]
                assert all("risk" not in results for _, results in seen)
                return
            assert request and request["request_id"] in text, (text, seen[-3:])
            assert request["estimate"]["cap"] == 500000
            count = len(seen)
            assert request["request_id"] in launch("--resume", rid)
            assert len(seen) == count
            assert not modes.decision(con, saved) and not saved["final_artifact"]
            (task,) = runs.tasks(con, rid)
            assert task["research_kind"] == "research" and task["status"] == "done"
            assert (
                con.execute(
                    "SELECT count(*) FROM events WHERE task_id=? AND kind='research_v2_settled'", (task["id"],)
                ).fetchone()[0]
                == 1
            )
            if answer == "deep":
                deep_run.append(rid)
            output = launch(
                "--resume",
                rid,
                "--request-id",
                request["request_id"],
                "--choice",
                "deep" if answer == "deep" else "finish",
            )
            resumed = runs.get(con, rid)
            if answer.startswith("finish"):
                assert resumed["status"] == "done", (output, seen[-3:])
                assert modes.mode(resumed) == "standard" and modes.quality(con, resumed) == "limited"
                assert modes.decision(con, resumed)["choice"] == "finish"
                assert not modes.pending(con, resumed)
                assert not runs.pending_options(con, rid)
                assert len(runs.nodes(con, rid)) == 1
                text = runs.artifact_text(runs.artifact(con, resumed["final_artifact"]))
                if answer in ("finish", "finish-deferred"):
                    (review,) = runs.tasks(con, rid, kind="final_review")
                    assert review["assignee"] == "10033" and review["status"] == "done"
                    assert len(runs.tasks(con, rid)) == 2
                else:
                    assert not runs.tasks(con, rid, kind="final_review")
                    assert "未能安排独立核查" in text and len(seen) == count
                assert _assessment()["impact"] in text
                assert _assessment()["conflict"] in text
                return
            assert modes.mode(resumed) == "deep"
            assert modes.decision(con, resumed)["choice"] == "deep"
            assert resumed["root_session"] == saved["root_session"]
            assert not modes.pending(con, resumed)
            assert runs.limits(resumed)["plan_approval"] is False
            assert len(runs.pending_options(con, rid)) == 2 and len(seen) > count
            assert [row["id"] for row in runs.tasks(con, rid, kind="research")] == [task["id"]]
            assert (
                con.execute(
                    "SELECT count(*) FROM events WHERE task_id=? AND kind='research_v2_settled'", (task["id"],)
                ).fetchone()[0]
                == 1
            )


def test_a_risk_produces_one_independent_review_or_disclosed_absence(board, tmp_path, monkeypatch):
    from misaka.core.research import report, workflow

    run = runs.create(board, workspace=tmp_path, question="Audit a source", limits={"mode": "standard"})
    root = runs.root(board, run["id"])
    tid = cards.create(board, str(tmp_path), "Read the source", "Inspect records", "10032")
    runs.link_task(board, run["id"], tid, kind="research", node=root, local_id="read")
    roster = [{"id": "10032"}, {"id": "10033"}, {"id": "10034"}]
    monkeypatch.setattr(planner, "sister_catalog", lambda *_, **__: roster)
    risks = []
    monkeypatch.setattr(report, "review_risks", lambda *args: risks, raising=False)
    assert workflow._final_reviewer(board, run, {}, {}) == (None, [])
    risks.extend(["ocr", "causal"])
    assert workflow._final_reviewer(board, run, {}, {}) == ("10033", risks)
    roster[:] = roster[:1]
    assert workflow._final_reviewer(board, run, {}, {}) == (None, risks)


async def test_mode_wait_does_not_allow_budget_or_automatic_activation_to_change_the_plan(lab):
    from misaka.core.research import modes, workflow

    request = await _await_upgrade(lab)
    run = runs.get(lab.con, lab.run["id"])
    with pytest.raises(ValueError):
        runs.update_limits(lab.con, run["id"], {"sister_parallel": 2})
    assert (await workflow.run(lab.con, {}, None, run_id=run["id"]))["upgrade"] == request
    assert not modes.decision(lab.con, run)
    with pytest.raises(ValueError):
        await workflow.run(lab.con, {}, None, run_id=run["id"], mode_choice=(request["request_id"], "deep"))
    runs.request_stop(lab.con, run["id"])
    with pytest.raises((InterruptedError, ValueError)):
        modes.choose(lab.con, run, request["request_id"], "finish")
    runs.set_state(lab.con, run["id"], driver_lock=run["driver_lock"], status="stopped")
    stopped = runs.get(lab.con, run["id"])
    with pytest.raises(ValueError):
        modes.choose(lab.con, stopped, request["request_id"], "finish")
    now = modes.pending(lab.con, stopped)
    assert now["request_id"] != request["request_id"] and now["version"] == request["version"]
    modes.choose(lab.con, stopped, now["request_id"], "finish")
    assert not runs.get(lab.con, run["id"])["stop_requested"]


def test_phase_budget_uses_only_known_same_phase_receipts_and_keeps_the_estimate(board, tmp_path):
    from misaka.core.platform import budget
    from misaka.core.research import modes

    run = runs.create(board, workspace=tmp_path, question="Audit a source", limits={"mode": "standard"})
    root = runs.root(board, run["id"])
    for i, amount in enumerate((45, 65, 37)):
        tid = cards.create(board, str(tmp_path), f"Read {i}", "Compare", "10032")
        runs.link_task(board, run["id"], tid, kind="research", node=root, local_id=str(i))
        estimate = modes.card_estimate(board, run, "research")
        tasks.add_event(board, tid, "research_task_budget", estimate)
        if i == 2:
            assert estimate["tokens"] == [45, 65]
        tasks.add_event(board, tid, "budget_usage", {"totalTokens": amount})
        if i < 2:
            board.execute("UPDATE tasks SET status='done',started_at=1,completed_at=5 WHERE id=?", (tid,))
    assert budget.settle_request(board, None, run["id"], 0, 22)
    grouped = {row["phase"]: row for row in modes.phase_budget(board, run)}
    assert grouped["coordinator"]["observed_tokens"] == 22
    assert grouped["research"]["observed_tokens"] == 147
    assert grouped["research"]["estimated_tasks"] == 1
    assert grouped["research"]["estimated_tokens"] == [45, 65]
    assert grouped["research"]["outstanding_tokens"] == [8, 28]
    assert grouped["research"]["remaining"] == 1
    assert sum(row["observed_tokens"] for row in grouped.values()) == budget.spent(board)
    assert "research" in modes.describe_budget(board, run)


def test_verify_entry_is_read_only_with_no_roster(monkeypatch):
    import sys
    from types import SimpleNamespace

    calls = []

    def verify(run_id, *, json_output):
        calls.append((run_id, json_output))
        return 7

    monkeypatch.setitem(sys.modules, "misaka.core.research.verification", SimpleNamespace(verify_cli=verify))
    parser = app._parser()
    result = app._cmd_research(parser.parse_args(["research", "verify", "r_example", "--json"]))
    assert result == 7 and calls == [("r_example", True)]


def test_setup_saves_only_mode_and_keeps_budget_and_approval(tmp_path, monkeypatch):
    from misaka.cli import setup_wizard
    from misaka.config import current_config, home

    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("MISAKA_HOME", str(tmp_path / "isolated"))
    settings = home.path("settings")
    settings.parent.mkdir(parents=True, exist_ok=True)
    settings.write_text(json.dumps({"research": {"token_cap": 45_000, "plan_approval": False}}), encoding="utf8")
    asked = []

    def pick(prompt, options, default):
        asked.append(default)
        return 1 - default

    monkeypatch.setattr(setup_wizard, "prompt_choice", pick)
    monkeypatch.setattr(setup_wizard.Wizard, "_openalex_key", lambda self: None)
    assert current_config()["research_mode"] == "standard"
    for mode in ("deep", "standard"):
        setup_wizard.Wizard().research()
        assert current_config()["research_mode"] == mode
        assert json.loads(settings.read_text(encoding="utf8"))["research"] == {
            "mode": mode,
            "token_cap": 45000,
            "plan_approval": False,
        }
    assert asked == [0, 1]


def test_standard_system_notice_and_choice_stay_out_of_deep_research_instructions():
    prompt = research.mode_notice([{"status": "active", "id": "r_one", "limits_json": '{"mode":"standard"}'}])
    assert "one focused follow-up" in prompt and "The red-team Sister she named" not in prompt
    assert research._feed_noise("research-mode-choice", {"run_id": "r_one"})


async def test_resume_tool_cannot_choose_or_leak_a_human_decision(lab, monkeypatch):
    from types import SimpleNamespace

    from misaka.core.research import modes, recovery, workflow

    request = await _await_upgrade(lab)
    rid = lab.run["id"]
    ticket = request["request_id"]
    run = runs.get(lab.con, rid)
    monkeypatch.setattr(research, "_con", lambda: lab.con)
    monkeypatch.setattr(research, "_cfg", dict)
    called = []

    async def fail(*args, **kwargs):
        called.append(kwargs)
        raise RuntimeError("A driver attempted to start")

    monkeypatch.setattr(workflow, "run", fail)
    part = research.ResearchPart()
    part.attach(SimpleNamespace(moments=SimpleNamespace(send_message=lambda *_: None)))
    ctx = SimpleNamespace(
        cwd=str(lab.tmp), isIdle=lambda: True, sessionManager=SimpleNamespace(sessionFile=run["root_session"])
    )
    selection = recovery.ResumeSelection(rid, run["root_session"], "waiting_input", (), run["origin_session"])
    command = part.commands[0]
    with pytest.raises(ValueError) as rejected:
        await command.request_handler(
            {
                "run_id": rid,
                "selection": selection,
                "user_confirmed": True,
                "action": "choose",
                "request_id": ticket,
                "choice": "deep",
            },
            ctx,
        )
    assert ticket not in str(rejected.value)
    assert modes.pending(lab.con, run)["request_id"] == ticket and not called
    monkeypatch.setenv("MISAKA_USAGE_TASK_ID", rid)
    with pytest.raises(SystemExit):
        app._cmd_research(
            app._parser().parse_args(["research", "--resume", rid, "--request-id", ticket, "--choice", "deep"])
        )


async def test_close_cancels_a_stopped_ticket_and_preserves_the_dispute(lab):
    from misaka.core.research import modes

    request = await _await_upgrade(lab)
    rid = lab.run["id"]
    lab.con.execute("UPDATE research_runs SET origin_session=? WHERE id=?", ("original", rid))
    runs.request_stop(lab.con, rid)
    runs.set_state(lab.con, rid, driver_lock=lab.run["driver_lock"], status="stopped")
    old = modes.pending(lab.con, runs.get(lab.con, rid))
    assert old["request_id"] != request["request_id"]
    assert runs.close(lab.con, rid, "original")
    closed = runs.get(lab.con, rid)
    with pytest.raises(ValueError):
        modes.choose(lab.con, closed, old["request_id"], "deep", reviewer="10033")
    current = modes.pending(lab.con, closed)
    assert current["request_id"] != old["request_id"] and current["conflict"] == old["conflict"]
    assert closed["stop_requested"] and not modes.decision(lab.con, closed)


def test_standard_synthesis_asynchronous_reviewer_and_followup_have_distinct_prompts(lab, monkeypatch):
    _standard(lab)
    inspected = []

    def call(_worker, _cfg, prompt, **_kwargs):
        inspected.append(prompt)
        return None, "Supported result", None

    monkeypatch.setattr(planner, "_call", call)
    planner.synthesize(lab.con, lab.run, {}, None, lab.root, [], followup=object(), left=1)
    text = inspected[0]
    assert "one focused follow-up" in text
    assert "The red team reviews the conclusion next" not in text
    assert "the node's red team stays" not in text


def test_upgrade_estimate_accounts_for_branch_count_and_measured_source_volume(board, tmp_path):
    from misaka.core.research import modes

    run = runs.create(board, workspace=tmp_path, question="Compare records", limits={"mode": "standard"})
    root = runs.root(board, run["id"])
    assert "tokens" not in modes._estimate(board, run, 2, 1000, source_count=5)
    for i, amount in enumerate([45, 65]):
        tid = cards.create(board, str(tmp_path), f"Read {i}", "Compare", "10032")
        runs.link_task(board, run["id"], tid, kind="research", node=root, local_id=str(i))
        tasks.add_event(board, tid, "budget_usage", {"totalTokens": amount})
        board.execute("UPDATE tasks SET status='done',started_at=1,completed_at=5 WHERE id=?", (tid,))
        board.execute(
            "INSERT INTO research_findings (id,run_id,task_id,text,claim_type,created_at) "
            "VALUES (?,?,?,'Value','fact',4)",
            (f"f{i}", run["id"], tid),
        )
        for line in (1, 2):
            board.execute(
                "INSERT INTO research_claims (finding_id,source_file,quote,evidence_sha,created_at) "
                "VALUES (?,?,?, ?,4)",
                (f"f{i}", f"sources/{i}.txt#L{line}", f"line {line}", str(i) * 64),
            )
    estimate = modes._estimate(board, run, 2, 1000, source_count=5)
    assert estimate["available"] == 890
    assert estimate["tokens"] == [90, 325]
    assert estimate["measured_sources"] == 2 and estimate["source_count"] == 5
    assert estimate["seconds"] == [4, 20]


@pytest.mark.parametrize(
    "text",
    [
        "There is no conflicting evidence and no causal inference.",
        "两份来源没有冲突，未发现反方证据。",
        "复算结果没有差异，表格字段均与原文一致。",
    ],
)
def test_simple_reports_explicitly_ruling_out_conflicts_are_not_flagged(board, tmp_path, text):
    from misaka.core.research import modes

    run = runs.create(board, workspace=tmp_path, question="Compare reports", limits={"mode": "standard"})
    assert not modes.review_risks(board, run, text)


def _sealed(con, project):
    original = runs.create(
        con,
        workspace=project,
        question="Compare the two surveys",
        limits={"mode": "standard", "plan_approval": False},
    )
    original_id = original["id"]
    artifact, path = runs.write_text(
        con,
        original_id,
        "final",
        "Sealed report",
        runs.run_path(original, "final.md"),
        "OLD_REPORT_SHOULD_NOT_BE_INJECTED",
        metadata={"quality": "limited"},
    )
    runs.set_state(con, original_id, phase="done", status="done", final_artifact=artifact)
    return runs.get(con, original_id), Path(path)


def test_linked_research_creates_a_deep_run_without_reusing_consent_or_copying_the_report(
    board, tmp_path, monkeypatch
):
    from misaka.core.research import modes, workflow

    old, path = _sealed(board, tmp_path)
    spec = research.parse_command(f"--from-run {old['id']} Compare definitions")
    assert spec["from_run"] == old["id"] and spec["limits"]["mode"] == "deep"
    assert spec["question"] == "Compare definitions"
    with pytest.raises(ValueError):
        research.parse_command(f"--mode standard --from-run {old['id']}")
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(app, "current_config", lambda: {"db": "fixture", "research_plan_approval": True})
    monkeypatch.setattr(app.db, "connect", lambda *_: board)
    monkeypatch.setattr(planner, "sister_catalog", lambda *_: [{"id": "10032"}])
    monkeypatch.setattr(cards, "init_project", Mock())
    launched = []

    async def drive(con, cfg, spawner, **kw):
        launched.append(kw["run_id"])
        return {"reason": "waiting_input"}

    monkeypatch.setattr(workflow, "run", drive)
    app._cmd_research(app._parser().parse_args(["research", "--from-run", old["id"]]))
    assert len(launched) == 1 and launched[0] != old["id"]
    linked = runs.get(board, launched[0])
    assert modes.mode(linked) == "deep" and runs.limits(linked)["plan_approval"] is True
    assert linked["question"] == old["question"]
    assert not runs.plan_started(board, linked["id"], runs.root(board, linked["id"])["id"])
    assert runs.summary(board, linked["id"])["from_run"] == old["id"]
    (ref,) = runs.artifacts(board, linked["id"], kind="prior_report")
    assert Path(ref["path"]) == path
    prompt = modes.linked_prompt(board, linked)
    assert old["id"] in prompt and path.name in prompt and ref["sha256"] in prompt
    assert "OLD_REPORT_SHOULD_NOT_BE_INJECTED" not in prompt
    assert runs.get(board, old["id"]) == old
    assert path.read_text(encoding="utf8") == "OLD_REPORT_SHOULD_NOT_BE_INJECTED"
    path.write_text("An external edit", encoding="utf8")
    with pytest.raises(ValueError):
        modes.linked_prompt(board, linked)


@pytest.mark.parametrize("reason", ["wrong_project", "unsealed", "wrong_mode", "edited"])
def test_linked_research_rejects_stale_out_of_scope_or_unfinished_reports(board, tmp_path, reason):
    old, path = _sealed(board, tmp_path)
    project = tmp_path
    if reason == "wrong_project":
        project = tmp_path / "other"
        project.mkdir()
    if reason == "unsealed":
        runs.set_state(board, old["id"], phase="active", status="active")
    if reason == "edited":
        path.write_text("Externally replaced", encoding="utf8")
    with pytest.raises(ValueError):
        runs.create(
            board,
            workspace=project,
            question="Follow up",
            from_run=old["id"],
            limits={"mode": "standard" if reason == "wrong_mode" else "deep"},
        )
    assert len(runs.listing(board)) == 1


async def test_chat_starts_a_new_linked_run_with_new_approval_only(board, tmp_path, monkeypatch):
    import asyncio
    from types import SimpleNamespace

    from misaka.core.research import workflow

    old, path = _sealed(board, tmp_path)
    monkeypatch.setattr(research, "_con", lambda: board)
    monkeypatch.setattr(research, "_cfg", lambda: {"research_plan_approval": True})
    monkeypatch.setattr(cards, "init_project", Mock())
    monkeypatch.delenv("MISAKA_NET_PANE", raising=False)
    launched = []
    ready = asyncio.Event()

    async def drive(con, cfg, spawner, **kwargs):
        launched.append(kwargs)
        ready.set()
        return {"reason": "waiting_input", "questions": ["Clarify scope."]}

    monkeypatch.setattr(workflow, "run", drive)
    part = research.ResearchPart()
    notices = []
    part.attach(SimpleNamespace(moments=SimpleNamespace(send_message=lambda *_: None)))
    ctx = SimpleNamespace(
        cwd=str(tmp_path),
        isIdle=lambda: True,
        sessionManager=SimpleNamespace(sessionId="new-window"),
        ui=SimpleNamespace(notify=lambda msg, _: notices.append(msg)),
    )
    try:
        await part.commands[0].handler(f"--from-run {old['id']} Recheck the assumptions", ctx)
        await asyncio.wait_for(ready.wait(), 5)
        (action,) = launched
        linked = runs.get(board, action["run_id"])
        assert not action["resume"] and linked["id"] != old["id"]
        assert linked["origin_session"] == "new-window" and linked["question"] == "Recheck the assumptions"
        assert runs.limits(linked)["mode"] == "deep" and runs.limits(linked)["plan_approval"] is True
        assert runs.summary(board, linked["id"])["from_run"] == old["id"]
        assert len(runs.listing(board)) == 2 and runs.get(board, old["id"]) == old
        assert path.read_text(encoding="utf8") == "OLD_REPORT_SHOULD_NOT_BE_INJECTED"
    finally:
        await part._cleanup({}, ctx)


def test_worker_cannot_start_a_linked_study(monkeypatch):
    monkeypatch.setenv("MISAKA_USAGE_TASK_ID", "r_worker")
    with pytest.raises(SystemExit, match="worker"):
        app._cmd_research(app._parser().parse_args(["research", "--from-run", "r_old"]))


async def test_automatic_first_upgrade_expansion_is_bound_to_selected_paths(lab):
    from misaka.core.research import modes, views

    request = await _await_upgrade(lab)
    con, rid = lab.con, lab.run["id"]
    modes.choose(con, runs.get(con, rid), request["request_id"], "deep")
    run = runs.get(con, rid)
    selected = runs.pending_options(con, rid)
    runs.set_node(con, lab.root["id"], status="closed")
    extra = runs.add_decision(con, rid, node=lab.root, round=1, origin="decide", index=0,
                              question="A separate possibility", stakes="More work", options=[
                                  {"label":"Known", "premise":"Old", "own":True},
                                  {"label":"Unproposed", "premise":"New"}])
    extra_id = next(x["id"] for x in runs.pending_options(con, rid) if x["decision_id"]==extra)
    def node(key):
        return {"question":"Research the option", "options":[key], "rationale":"More evidence"}

    planned = [node(x["id"]) for x in selected]
    payload = {"nodes":planned + [node(extra_id)], "joins":[], "not_pursued":[], "relations":[], "coverage":[]}
    with pytest.raises(ValueError, match="not_pursued") as exc:
        views.resolve_reconcile(con, run, payload)
    assert extra_id in str(exc.value)
    assert len(runs.nodes(con,rid)) == 1
    payload["nodes"] = planned
    payload["not_pursued"] = [{"option":extra_id, "reason":"Outside this upgrade."}]
    result = views.resolve_reconcile(con, run, payload)
    assert [n["options"] for n in result["nodes"]] == [[x["id"]] for x in selected]
    assert result["not_pursued"][0]["option"] == extra_id
