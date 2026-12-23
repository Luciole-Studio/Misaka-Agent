"""Paired local replays of the completed 1906 newspaper study. No model endpoint is called."""
from __future__ import annotations

import argparse
import asyncio
import json
import os
import sys
import time
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parents[1]))
from run_studies import save

from misaka.ai.api._common import _empty_usage
from misaka.ai.api.openai_completions import _buildParams
from misaka.ai.types import Context, Model
from misaka.ai.utils.transcript import (
    getCurrentSystemMessage,
    getCurrentSystemPrompt,
    getCurrentTools,
    normalizeContext,
)
from misaka.core.messages import convertToLlm
from misaka.core.session_manager import SessionManager
from misaka.core.tools.read import createReadToolDefinition
from misaka.extensions.misaka_lcm.host import context_engine as ce
from misaka.extensions.misaka_lcm.host import ingest, storage
from misaka.extensions.misaka_lcm.native.request_pressure import (
    _preflight_request_tokens,
)
from misaka.extensions.misaka_lcm.vendor import engine as vendor
from misaka.extensions.misaka_lcm.vendor.escalation import _deterministic_truncate
from misaka.extensions.misaka_lcm.vendor.externalize import extract_externalized_ref
from misaka.extensions.misaka_lcm.vendor.message_content import normalize_content_value
from misaka.utils.values import read_field


def model():
    return Model(id="deepseek-flash", name="deepseek-flash", provider="westlake", api="openai-completions",
                 baseUrl="http://127.0.0.1:9", reasoning=False, input=["text"], contextWindow=128_000,
                 maxTokens=8192, cost={"input": 0, "output": 0, "cacheRead": 0, "cacheWrite": 0})


def session(directory, system=None):
    directory.mkdir(parents=True)
    manager = SessionManager.create(str(directory), str(directory / "sessions"))
    manager.appendCustomEntry("lcm-project", {"workspace": str(directory)})
    if system is not None:
        manager.appendMessage(system)
    return storage.context(SimpleNamespace(cwd=str(directory), model=model(), sessionManager=manager), directory)


def payload(ctx):
    messages = ctx.sessionManager.buildSessionProjection().messages
    return _buildParams(ctx.model, normalizeContext(Context(messages=convertToLlm(messages))))


def metadata(ctx):
    messages = ctx.sessionManager.buildSessionProjection().messages
    prompt = getCurrentSystemPrompt(messages)
    tools = [t.model_dump(mode="json", exclude_none=True) for t in getCurrentTools(messages)]
    built = ce.bound_engine(ctx)
    adapter = SimpleNamespace(_usage_anchor=None, tools=tools, api_mode=built.api_mode, provider=built.provider,
                              model=built.model, base_url=built.base_url)
    tokens = _preflight_request_tokens(adapter, ingest.Replay(messages).messages, prompt)
    return tokens, {"reason": "threshold", "preflight": True, "allowCompression": True, "model": ctx.model,
                    "systemPrompt": prompt, "tools": tools, "messages": messages}


def preflight(ctx):
    tokens, event = metadata(ctx)
    start = time.perf_counter()
    prepared = ce.prepare(event, ctx)
    result = ce.compact(prepared) if prepared is not None else None
    if result is not None:
        ctx.sessionManager.appendCompaction(result.summary, result.firstKeptEntryId, result.tokensBefore,
                                            details=result.details, contextMessages=result.contextMessages,
                                            contextSummaries=result.contextSummaries)
    ms = (time.perf_counter() - start) * 1000
    after, _ = metadata(ctx)
    actual = payload(ctx)
    serialized = json.dumps(actual["messages"], separators=(",", ":"), ensure_ascii=False).encode("utf-8")
    return {"before_estimated_input": tokens, "after_estimated_input": after,
            "sdk_messages_utf8_bytes": len(serialized), "preflight_and_publication_ms": round(ms, 2),
            "published": result.summary if result else None}, actual


def read_text(message):
    content = read_field(message, "content")
    if isinstance(content, str):
        return content
    return "\n".join(read_field(part, "text", "") for part in content or [] if read_field(part, "type") == "text")


def expand_reference(built, ref, expected):
    chunks, offset = [], 0
    begin = time.perf_counter()
    while True:
        data = json.loads(built.handle_tool_call("lcm_expand", {"externalized_ref": ref,
                                 "content_offset": offset, "max_tokens": 512}))
        if "content" not in data:
            raise ValueError(f"Externalized result could not be read: {data.get('error', 'missing content')}")
        chunks.append(data["content"])
        if not data.get("has_more"):
            break
        following = data["next_content_offset"]
        if following <= offset:
            raise ValueError("LCM expansion cursor did not advance")
        offset = following
    return {"readback_pages": len(chunks), "exact_recovery": "".join(chunks) == expected,
            "readback_ms": round((time.perf_counter() - begin) * 1000, 2)}


async def read_inputs(study):
    pages = study / "pages"
    tool = createReadToolDefinition(str(pages))
    catalog = json.loads((pages / "catalog.json").read_text(encoding="utf-8"))
    selected = [p for p in catalog if p["image"] == 1]
    results = []
    for page in selected:
        call = "read-" + page["id"]
        args = {"path": page["text_file"]}
        receipt = await tool.execute(call, args)
        blocks = [item.model_dump(mode="json", exclude_none=True) for item in receipt.content]
        results.append((page, {"role": "assistant", "timestamp": 2, "api": "openai-completions",
                        "provider": "westlake", "model": "deepseek-flash", "usage": _empty_usage(),
                        "stopReason": "toolUse", "content": [{"type": "toolCall", "name": "read", "id": call,
                                                             "arguments": args}]},
                        {"role": "toolResult", "toolCallId": call, "toolName": "read", "content": blocks,
                         "isError": False, "timestamp": 3}))
    return results


def paging_arm(parent, inputs, enabled):
    controls = {"LCM_LARGE_OUTPUT_EXTERNALIZATION_ENABLED": str(int(enabled)),
                "LCM_LARGE_OUTPUT_ACTIVE_REPLAY_STUBBING_ENABLED": str(int(enabled))}
    if enabled:
        controls["LCM_LARGE_OUTPUT_ACTIVE_REPLAY_STUB_THRESHOLD_TOKENS"] = "2048"
    result = []
    with patch.dict(os.environ, controls):
        for page, assistant, receipt in inputs:
            ctx = session(parent / page["id"])
            try:
                manager = ctx.sessionManager
                manager.appendMessage({"role": "user", "content": "Read the newspaper front page.", "timestamp": 1})
                manager.appendMessage(assistant)
                manager.appendMessage(receipt)
                row, params = preflight(ctx)
                tool_message, = [m for m in params["messages"] if m["role"] == "tool"]
                text = tool_message["content"]
                ref = extract_externalized_ref(text)
                row.update(page=page["id"], tool="read", tool_receipt_chars=len(read_text(receipt)),
                           outgoing_tool_chars=len(text), referenced=bool(ref))
                loc = Path(manager.getSessionFile())
                manager.rewrite_file()
                ce.close_all()
                reopened = SessionManager.openInMemory(str(loc))
                cold = storage.context(SimpleNamespace(cwd=ctx.cwd, model=ctx.model, sessionManager=reopened), ctx.cwd)
                built = ce.bound_engine(cold)
                if ref:
                    expected = normalize_content_value(ingest.to_upstream(receipt)["content"])
                    row.update(expand_reference(built, ref, expected))
                else:
                    start = time.perf_counter()
                    saved, = [m["content"] for m in payload(cold)["messages"] if m["role"] == "tool"]
                    row.update(exact_recovery=(saved == read_text(receipt)), readback_pages=0,
                               readback_ms=round((time.perf_counter() - start) * 1000, 2))
                row["sidecar_bytes"] = sum(p.stat().st_size for p in Path(built._config.large_output_externalization_path).glob("*.json"))
                result.append(row)
            finally:
                ce.close_all()
    return result


def original_reading_turns(study, progress):
    source = SessionManager.openInMemory(progress["session_file"])
    branch = [e["message"] for e in source.getBranch() if e.get("type") == "message"]
    system = getCurrentSystemMessage(source.buildSessionProjection().messages)
    turns, cursor = [], 0
    for turn in progress["turns"]:
        label = turn["label"]
        if not label.startswith("batch-"):
            continue
        expected = (study / "turns" / (label + "-prompt.txt")).read_text(encoding="utf-8").rstrip()
        while cursor < len(branch) and (read_field(branch[cursor], "role") != "user" or read_text(branch[cursor]).rstrip() != expected):
            cursor += 1
        if cursor + 1 >= len(branch):
            raise ValueError(f"Could not find original input for {label}")
        user = branch[cursor]
        cursor += 1
        messages = []
        while cursor < len(branch) and read_field(branch[cursor], "role") != "user":
            messages.append(branch[cursor])
            cursor += 1
        if not messages or read_field(messages[-1], "stopReason") != "stop":
            raise ValueError(f"Missing completed original response for {label}")
        turns.append((label, user, messages))
    return system, turns


def read_early_fact(directory, saved_session):
    reopened = SessionManager.openInMemory(str(saved_session))
    cold = storage.context(SimpleNamespace(cwd=str(directory), model=model(), sessionManager=reopened), directory)
    built = ce.bound_engine(cold)
    ce.sync(cold)
    start = time.perf_counter()
    checked = []
    for term in ('"18-evening-p01"', "Stover"):
        search = json.loads(built.handle_tool_call("lcm_grep", {"query": term, "role": "user", "limit": 20}))
        matches = [m for m in search.get("results", []) if m.get("type") == "message"]
        checked.append({"query": term, "message_hits": len(matches)})
        for hit in matches:
            data = json.loads(built.handle_tool_call("lcm_expand", {"store_id": hit["store_id"], "max_tokens": 1600}))
            text = str(data.get("content", ""))
            if "18-evening-p01" in text and "Communication by Wire Is Practically Cut Off" in text:
                return {"recovered_early_fact": True, "recovered_store_id": hit["store_id"], "lookup": checked,
                        "search_and_readback_ms": round((time.perf_counter() - start) * 1000, 2)}
    return {"recovered_early_fact": False, "lookup": checked,
            "search_and_readback_ms": round((time.perf_counter() - start) * 1000, 2)}


def threshold_arm(directory, turns, system, threshold):
    controls = {"LCM_CONTEXT_THRESHOLD": str(threshold)} if threshold is not None else {}
    observations, summary_count = [], 0

    def summarize(*, text, l3_truncate_tokens, **_):
        nonlocal summary_count
        summary_count += 1
        return _deterministic_truncate(text, l3_truncate_tokens), 3

    with patch.dict(os.environ, controls), patch.object(vendor, "summarize_with_escalation", summarize):
        ctx = session(directory, system)
        try:
            manager = ctx.sessionManager
            built = ce.bound_engine(ctx)
            for label, user, later in turns:
                manager.appendMessage(user)
                item, _ = preflight(ctx)
                item["turn"] = label
                observations.append(item)
                for message in later:
                    manager.appendMessage(message)
            manager.rewrite_file()
            ce.close_all()
            return {"threshold_fraction": built.context_threshold, "threshold_tokens": built.threshold_tokens,
                    "assembly_cap": built._effective_assembly_token_cap(), "turns": observations,
                    "published_count": sum(row["published"] is not None for row in observations),
                    "offline_summary_count": summary_count, **read_early_fact(directory, manager.getSessionFile()),
                    "total_preflight_ms": round(sum(row["preflight_and_publication_ms"] for row in observations), 2),
                    "sum_final_input_estimates": sum(row["after_estimated_input"] for row in observations)}
        finally:
            ce.close_all()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--study", required=True, type=Path, help="The completed 04-archive folder")
    parser.add_argument("--out", required=True, type=Path, help="A new local replay folder")
    parser.add_argument("--readback-only", action="store_true", help="Check the two saved threshold branches")
    parser.add_argument("--counter", choices=("estimate", "cl100k_base"), default="estimate",
                        help="Pin one counter throughout both arms. cl100k_base requires its cached encoding.")
    args = parser.parse_args()
    study, out = args.study.resolve(), args.out.resolve()
    out.mkdir(parents=True, exist_ok=args.readback_only)
    for k in list(os.environ):
        if k.startswith("LCM_"):
            del os.environ[k]
    os.environ.update(MISAKA_HOME=str(out / "home"), MISAKA_OFFLINE="1", LCM_EMBEDDINGS_ENABLED="false",
                      LCM_PROACTIVE_RECALL_ENABLED="false", LCM_ASSERTION_EXTRACTION_ENABLED="false",
                      LCM_TEMPORAL_ROLLUPS_ENABLED="false")
    if args.readback_only:
        paired = json.loads((out / "paired.json").read_text(encoding="utf-8"))
        for arm in ("threshold_default", "threshold_65"):
            folder = out / arm
            saved, = (folder / "sessions").glob("*.jsonl")
            try:
                paired[arm].update(read_early_fact(folder, saved))
            finally:
                ce.close_all()
        save(out / "paired.json", paired)
        if not all(paired[arm]["recovered_early_fact"] for arm in ("threshold_default", "threshold_65")):
            raise SystemExit("Early source not recovered")
        return
    # The production encoder can arrive after the initial two-second wait.
    # A paired experiment must keep one estimator for the whole process.
    from misaka.extensions.misaka_lcm.vendor import tokens
    if args.counter == "estimate":
        tokens._load_encoder = lambda: None
    else:
        import hashlib
        import tempfile
        cache = Path(os.getenv("TIKTOKEN_CACHE_DIR") or os.getenv("DATA_GYM_CACHE_DIR")
                     or Path(tempfile.gettempdir()) / "data-gym-cache")
        source = cache / "9b5ad71b2ce5302211f9c61530b329a4922fc6a4"
        if (not source.is_file() or hashlib.sha256(source.read_bytes()).hexdigest()
                != "223921b76ee99bde995b7ff738513eef100fb51d18c93597a113bcffe865b2a7"):
            raise RuntimeError("Missing or invalid cached cl100k_base encoding")
        tokens._load_encoder()
    bound = tokens._get_encoder()
    if (bound is not None) != (args.counter == "cl100k_base"):
        raise RuntimeError("Wrong token counter for paired replay")
    live = json.loads((study / "progress.json").read_text(encoding="utf-8"))
    data = {"source_run": live["session_id"], "token_counter": args.counter, "model_calls": 0, "provider_usage": None,
            "paging_inputs": "Real read tool output on the six original front pages; the live study ingested page text as user messages.",
            "threshold_inputs": "33 original report groups with their original messages in order; both arms use the same deterministic LCM summary fallback and no provider usage anchor."}
    inputs = asyncio.run(read_inputs(study))
    for name, enabled in (("paging_off", False), ("paging_2048", True)):
        data[name] = paging_arm(out / name, inputs, enabled)
        save(out / "paired.json", data)
    system, turns = original_reading_turns(study, live)
    for name, threshold in (("threshold_default", None), ("threshold_65", 0.65)):
        data[name] = threshold_arm(out / name, turns, system, threshold)
        save(out / "paired.json", data)
    if len(turns) != live["group_count"] or not any(row["referenced"] for row in data["paging_2048"]):
        raise SystemExit("The planned trigger or original series was not observed")
    if (not all(row["exact_recovery"] for key in ("paging_off", "paging_2048") for row in data[key])
            or not all(data[k]["recovered_early_fact"] for k in ("threshold_default", "threshold_65"))):
        raise SystemExit("One of the original receipts or early sources was not recovered")
    print(out / "paired.json")


if __name__ == "__main__":
    main()
