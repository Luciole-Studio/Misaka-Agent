"""Compare four known local changes using the Chat Completions adapter and a loopback server."""

import argparse
import asyncio
import json
import os
import sys
from pathlib import Path
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))


async def run(folder):
    from misaka.ai.api.openai_completions import stream
    from misaka.ai.context_diagnostics import RequestHistory, diagnostic_history
    from misaka.ai.runtime_observation import observation_context, observation_sink
    from misaka.ai.types import Context, SystemMessage, Tool, UserMessage
    from misaka.ai.utils.transcript import getToolStateChanges
    from misaka.cli.trace import report
    from misaka.core.runtime_trace import Scope, SessionTrace
    from tests.http_capture import captureServer
    from tests.test_openai_runtime_observation import _model, _reply

    fixed = {"prompt_tokens": 10, "completion_tokens": 2, "total_tokens": 12}
    source = SimpleNamespace(getSessionId=lambda: "fixture", getLeafId=lambda: None)
    trace = SessionTrace("fixture", scope=Scope("context-examples", True))
    a = Tool(name="read", description="Read a page", parameters={"type": "object", "properties": {"page": {"type": "integer"}}})
    b = a.model_copy(update={"parameters": {"properties": {"page": {"type": "integer"}}, "type": "object"}})
    changes = getToolStateChanges([a], [b])
    head = SystemMessage(content="Use edition A.", toolsAdded=[a], timestamp=1)
    q = UserMessage(content="Read the first passage.", timestamp=2)
    tail = UserMessage(content="Now read the next passage.", timestamp=4)
    with captureServer(lambda _: _reply(fixed)) as server, observation_sink(trace.observe), diagnostic_history(RequestHistory(source)):
        model = _model(server.baseUrl)

        async def send(id, messages):
            with observation_context(request_id=id, auxiliary=False, purpose="main"):
                result = await stream(model, Context(messages=messages), {"apiKey": "loopback", "maxRetries": 0}).result()
                if result.stopReason != "stop":
                    raise RuntimeError(f"Unexpected loopback stop: {result.stopReason}")
                return result

        answer = await send("baseline", [head, q])
        history = [head, q, answer, tail]
        await send("append", history)
        history[0] = head.model_copy(update={"content": "Use edition B."})
        await send("early-system", history)
        history.append(SystemMessage(content="", toolsAdded=changes.toolsAdded, toolsRemoved=changes.toolsRemoved, timestamp=5))
        await send("schema-spelling", history)
        bodies = [r.body for r in server.requests]
    result = report("context-examples")
    result["fixture"] = {"usage_source": "local HTTP fixture", "schema_removed": [t.name for t in changes.toolsRemoved],
                         "schema_added": [t.name for t in changes.toolsAdded], "http_requests": len(bodies),
                         "old_messages_survive_append": bodies[1]["messages"][:len(bodies[0]["messages"])] == bodies[0]["messages"],
                         "final_tools_bytes_changed": json.dumps(bodies[2].get("tools")) != json.dumps(bodies[3].get("tools"))}
    (folder / "requests.json").write_text(json.dumps(result, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    assert [r["request_id"] for r in result["context_requests"]] == ["baseline", "append", "early-system", "schema-spelling"]
    assert result["context_requests"][1]["sdk_params"]["status"] == "append"
    assert result["context_requests"][2]["sdk_params"]["counts"]["system_first_change"] == 0
    assert len(bodies) == 4 and result["fixture"]["old_messages_survive_append"]
    for entry in result["context_requests"]:
        print(entry["request_id"], entry["sdk_params"]["status"], entry["sdk_params"]["counts"])


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output", type=Path, help="A new evidence directory")
    output = parser.parse_args().output.resolve()
    output.mkdir(parents=True, exist_ok=False)
    os.environ.update(MISAKA_HOME=str(output / "home"), MISAKA_OFFLINE="1", NO_PROXY="127.0.0.1,localhost")
    asyncio.run(run(output))
