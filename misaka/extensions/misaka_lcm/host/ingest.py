"""misaka's session shapes -> the OpenAI-shaped message dicts upstream ingests.

Upstream's contract with its host is one list per turn: *the messages the model is
actually being sent*, growing as the turn appends and shrinking when compaction
rewrites it. misaka's equivalent is ``buildSessionContext(branch).messages`` -- and
that includes the compaction-summary message, which is why it is converted here rather
than dropped. Upstream recognises its own summary scaffold, keeps it out of the durable
store, and its ingest cursor counts it, so replaying it is what keeps the cursor and the
store in step across a compaction.

Structured content is preserved for upstream's canonical JSON storage and payload
protection. Text extraction is reserved for identifying the human question.

Reasoning is not content. Hermes keeps a model's thinking out of ``content`` (its runtime
drops ``thinking``/``reasoning``/``redacted_thinking`` parts and carries reasoning text in
a field of its own), so upstream never stores it, and pi's ``thinkingSignature`` -- an
opaque provider token -- has no place in a durable archive at all: it was being
externalized as a "large output" (2026-09-18, B5). The provider replay is built from pi's
live messages, never from this store, so nothing the provider needs is lost here.
"""

from __future__ import annotations

import dataclasses
import json

from misaka.core.messages import convertToLlm
from misaka.utils.values import read_field

_OMITTED = "[{kind} omitted]"

_NOT_CONTENT = frozenset({"toolCall", "thinking"})

NOTICE = "notice"
AGENT = "agent"


def is_task_message(message) -> bool:
    """Native task ingress, before logs and summaries become provider user turns: a user
    prompt, or a custom message its sender marked as opening a turn (``moments.TURN``)."""
    from misaka.core.moments import TURN

    role = read_field(message, 'role')
    if role == 'user':
        return True
    if role == 'custom' or read_field(message, 'type') == 'custom_message':
        details = read_field(message, 'details')
        return isinstance(details, dict) and details.get(TURN) is True
    return False


def archive_role(message) -> str | None:
    """Who a custom message is in the archive, or None for a role it keeps. ``convertToLlm`` makes
    every custom message a user turn, which is right for the model and wrong for upstream, whose
    summaries, focus and preserved objective read a user row as the user asking. Only a task
    message is that (``is_task_message``): mail reads ``agent:<sender>``, anything else ``notice``.
    The role lives in the archive only: ``Replay.restore`` gives the model the original."""
    from misaka.core.moments import SENDERS

    if read_field(message, 'role') != 'custom' and read_field(message, 'type') != 'custom_message':
        return None
    if is_task_message(message):
        return None
    details = read_field(message, 'details')
    senders = details.get(SENDERS) if isinstance(details, dict) else None
    return f"{AGENT}:{','.join(senders)}" if senders else NOTICE


def is_archive_role(role) -> bool:
    return role == NOTICE or str(role).startswith(AGENT + ":")


def install() -> None:
    """Let ``lcm_grep(role=...)`` ask for the roles ``archive_role`` writes."""
    from ..vendor import tools
    original = tools._parse_grep_role
    if getattr(original, "misaka_archive_roles", False):
        return

    def parse(value):
        role = str(value or "").strip()
        return (role, None) if is_archive_role(role) else original(value)

    parse.misaka_archive_roles = True
    tools._parse_grep_role = parse


def is_memory(message) -> bool:
    """Whether a message belongs in the archive: everything but a custom message its sender
    marked ``moments.MEMORY`` False (a feed entry the model is never shown again), and but
    a system message (pi 0.87: the prompt and tool declarations ride the transcript as
    system messages; they are prompt state, not conversation, and the compaction entry
    carries their replay -- the engine must neither archive nor replace them)."""
    from misaka.core.moments import MEMORY

    if read_field(message, 'role') == 'system':
        return False
    details = read_field(message, 'details')
    return not (isinstance(details, dict) and details.get(MEMORY) is False)


def _text_of(content) -> str:
    """Extract display/anchor text without using it as the durable representation."""
    if content is None:
        return ""
    if isinstance(content, str):
        return content
    parts = []
    for block in content:
        kind = read_field(block, "type")
        if kind == "text":
            parts.append(str(read_field(block, "text") or ""))
        elif kind == "image":
            parts.append(_OMITTED.format(kind=str(read_field(block, "mimeType") or "image")))
        elif kind in {"thinking", "toolCall"}:
            continue
        else:
            parts.append(_OMITTED.format(kind=str(kind or "content")))
    return "\n".join(part for part in parts if part)


def _tool_calls_of(content) -> list[dict] | None:
    """The assistant's tool calls, in the OpenAI shape upstream pairs against."""
    if not isinstance(content, list):
        return None
    calls = [
        {
            "id": str(read_field(block, "id") or ""),
            "type": "function",
            "function": {
                "name": str(read_field(block, "name") or ""),
                "arguments": json.dumps(read_field(block, "arguments") or {}, ensure_ascii=False),
            },
        }
        for block in content
        if read_field(block, "type") == "toolCall"
    ]
    return calls or None


def to_upstream(message) -> dict:
    """One converted LLM-shaped message.

    Optional keys are omitted rather than set to ``None``: upstream reads ``tool_calls``
    with ``msg.get("tool_calls", [])`` and iterates the result, so an explicit ``None``
    is not the same thing as an absent key.
    """
    role = str(read_field(message, "role"))
    content = read_field(message, "content")
    timestamp = read_field(message, "timestamp")
    if isinstance(content, list):
        content = [block.model_dump(mode="json", exclude_none=True)
                   if hasattr(block, "model_dump") else dict(block)
                   for block in content if read_field(block, "type") not in _NOT_CONTENT]
        content = [
            {"type": "image_url", "image_url": {
                "url": f"data:{block['mimeType']};base64,{block['data']}"}}
            if block.get("type") == "image" else block for block in content
        ]
    converted = {"role": "tool" if role == "toolResult" else role, "content": content}
    if timestamp is not None:
        converted["timestamp"] = float(timestamp) / 1000
    if role == "assistant":
        converted["tool_calls"] = _tool_calls_of(read_field(message, "content")) or []
    if role == "toolResult":
        converted["tool_call_id"] = str(read_field(message, "toolCallId") or "")
        converted["tool_name"] = str(read_field(message, "toolName") or "")
    return converted


def _rows(message) -> list[dict]:
    """One native message as upstream rows, under the role it has in the archive."""
    role = archive_role(message)
    rows = [to_upstream(converted) for converted in convertToLlm([message])]
    return [{**row, "role": role} for row in rows] if role else rows


def upstream_messages(messages) -> list[dict]:
    """A misaka active context (``buildSessionContext(...).messages``), converted; what its
    sender marked as not memory is left out, here and only here, so the live view, the
    session's originals and the replay alignment all agree on the same list."""
    return [row for message in messages if is_memory(message) for row in _rows(message)]



def source_messages(messages):
    """Compare source content without a custom entry's regenerated timestamp.

    SessionManager timestamps custom entries when persisting them, independently
    of the live wrapper's creation time. Raw user/assistant/tool timestamps remain
    part of the identity. Assistant completion state also distinguishes a failed
    attempt from a successful response with otherwise identical wire content.
    """
    projected = []
    for message in messages:
        group = upstream_messages([message])
        if read_field(message, 'role') == 'custom':
            for row in group:
                row.pop('timestamp', None)
        elif read_field(message, 'role') == 'assistant':
            # Reasoning and signatures never enter the archive. The in-memory
            # comparison must still distinguish a different replay or attempt.
            native = convertToLlm([message])[0]
            for row in group:
                row.update(stopReason=read_field(message, 'stopReason'),
                           errorMessage=read_field(message, 'errorMessage'),
                           nativeBlocks=native.content, requestId=native.requestId,
                           model=(native.provider, native.api, native.model))
        elif read_field(message, 'role') == 'toolResult':
            for row in group:
                row.update(isError=read_field(message, 'isError'), details=read_field(message, 'details'))
        projected.extend(group)
    return projected


DROPPABLE_STOPS = frozenset({'error', 'length', 'aborted'})


def align_sources(messages, originals):
    """Positions of the live view's messages in the saved view, or None when they cannot be aligned.

    Native retries remove failed/truncated assistants only from live context. They
    may occur anywhere in the append-only archive after later turns arrive. Match
    in reverse so identical retry attempts retain the last occurrence, as the native
    retry loop does. No successful message, tool result or user turn may be skipped.
    """
    incoming, saved = source_messages(messages), source_messages(originals)
    indices = []
    pending = len(incoming) - 1
    for index in range(len(saved) - 1, -1, -1):
        row = saved[index]
        if pending >= 0 and incoming[pending] == row:
            indices.append(index)
            pending -= 1
        elif row['role'] != 'assistant' or row.get('stopReason') not in DROPPABLE_STOPS:
            break
    else:
        if pending == -1:
            return indices[::-1]
    return None


def _brief(row):
    content = row.get('content')
    text = content if isinstance(content, str) else json.dumps(content, ensure_ascii=False)
    return (f"role={row.get('role')} stop={row.get('stopReason')} tool_calls={len(row.get('tool_calls') or [])} "
            f"len={len(text)}")


def describe_mismatch(messages, originals):
    """What differs between the two views, for the log: counts, the first differing index, both sides."""
    incoming, saved = source_messages(messages), source_messages(originals)
    first = next((i for i, pair in enumerate(zip(incoming, saved)) if pair[0] != pair[1]), None)
    text = f'active={len(incoming)}, snapshot={len(saved)}, first_mismatch={first}'
    if first is not None:
        text += f'; live: {_brief(incoming[first])}; saved: {_brief(saved[first])}'
    return text


def source_indices(messages, originals):
    """``align_sources`` for callers that treat a failed alignment as an error."""
    positions = align_sources(messages, originals)
    if positions is None:
        raise ValueError('LCM request messages do not belong to the transcript snapshot '
                         f'({describe_mismatch(messages, originals)})')
    return positions


def session_id(ctx) -> str:
    """The misaka session id, which is LCM's session identity."""
    try:
        return str(ctx.sessionManager.getSessionId())
    except Exception:  # noqa: BLE001 - a session without an id is addressed by nothing
        return ""


SOURCE = '_misaka_replay_source'
NATIVE_METADATA = frozenset({'_compressed_summary', '_compressed_summary_has_user_turn',
                             '_micro_compact_marker', '_inflight_replay_merged'})


def _select_recorded_row(rows, originals):
    """Only raw receipts can distinguish a correction from a duplicate after compression."""
    from misaka.ai.api.tool_replay import select_receipt
    from misaka.ai.context_diagnostics import context_event

    def observe(reason, index):
        context_event("context_cleaning", reason=reason, call_id=rows[0]["tool_call_id"],
                      counts={"receipt_index": index})

    receipts = []
    for row in rows:
        source = row[SOURCE]
        [receipt] = convertToLlm([originals[source]])
        if (receipt.role != "toolResult" or receipt.toolCallId != row.get("tool_call_id")
                or receipt.toolName != row.get("tool_name")):
            raise ValueError("LCM changed tool result identity during compression")
        receipts.append((source, receipt))
    chosen = select_receipt(receipts, observe)
    if not chosen:
        return rows[0]  # All candidates are explicitly synthetic.
    return next(row for row in rows if row[SOURCE] == chosen[0])


def order_closed_tool_results(messages, scaffolds, originals=None):
    """Reorder only a full set of adjacent native receipts belonging to one assistant.

    Source ordinals prove that selection did not remove an intervening record.
    Checkpoint scaffolds and engine-generated rows cannot establish a real receipt.
    """
    from ..vendor.message_analysis import _tool_call_id

    ordered, offset = messages, 0
    for index, assistant in enumerate(messages):
        calls = assistant.get("tool_calls") if assistant.get("role") == "assistant" else None
        if not calls:
            continue
        source = assistant.get(SOURCE)
        end = index + 1 + len(calls)
        if type(source) is not int or source in scaffolds or end > len(messages):
            continue
        while end < len(messages) and messages[end].get("role") == "tool":
            end += 1
        if end > index + 1 + len(calls) and originals is None:
            continue
        results = messages[index + 1:end]
        if any(row.get("role") != "tool" for row in results):
            continue
        ids = [_tool_call_id(call) for call in calls]
        result_ids = [str(row.get("tool_call_id") or "").strip() for row in results]
        if ids == result_ids or not all(ids) or len(set(ids)) != len(ids) or set(ids) != set(result_ids):
            continue
        if any(type(row.get(SOURCE)) is not int for row in results):
            continue
        sources = {row[SOURCE] for row in results}
        if sources != set(range(source + 1, source + len(results) + 1)) or sources & scaffolds:
            continue
        names = {id_: (call.get("function") or {}).get("name") for id_, call in zip(ids, calls, strict=True)}
        if any(row.get("tool_name") != names[id_] for id_, row in zip(result_ids, results, strict=True)):
            continue
        by_id = {id_: [] for id_ in ids}
        for id_, row in zip(result_ids, results, strict=True):
            by_id[id_].append(row)
        selected = [rows[0] if len(rows) == 1 else _select_recorded_row(rows, originals) for rows in by_id.values()]
        if ordered is messages:
            ordered = messages.copy()
        ordered[index + 1 - offset:end - offset] = selected
        offset += len(results) - len(selected)
    return ordered


def preserve_sources(before, after):
    """Ingest preserves ordinal positions, including cached sanitized replacements, and each
    row's entry binding (``entry_rows.KEY``): a cached replay remembered from a tagged list must
    not hand its tags to an untagged one, whose ``Replay.unchanged`` compares whole rows."""
    from .entry_rows import KEY

    if len(before) != len(after):
        raise ValueError('LCM ingest changed message cardinality')
    result = []
    for original, replay in zip(before, after):
        if all(original.get(key) == replay.get(key) for key in (SOURCE, KEY)):
            result.append(replay)
        else:
            replay = dict(replay)
            for key in (SOURCE, KEY):
                replay.pop(key, None)
                if key in original:
                    replay[key] = original[key]
            result.append(replay)
    return result


def _same_content(a, b):
    """Content equality that treats every spelling of "no content" alike."""
    empty = ('', [], None)
    return (a in empty and b in empty) or a == b


def _plain(message):
    """One message as a comparable dict, receipt time left out."""
    if hasattr(message, 'model_dump'):
        data = message.model_dump(mode='json', exclude_none=True)
    elif dataclasses.is_dataclass(message):
        data = dataclasses.asdict(message)
    else:
        data = dict(message)
    return {key: value for key, value in data.items() if key != 'timestamp'}


class Replay:
    """Lossless native join for the engine's whole-context replacement.

    Untouched rows retain native metadata; changed rows replace only the fields LCM
    changed. Newly generated scaffold/stub messages get native shapes, not the
    metadata of an arbitrary original that happens to have the same text.
    """
    def __init__(self, messages):
        import copy
        self.originals = []
        self.messages = []
        for message in messages:
            if not is_memory(message):
                continue
            for row in _rows(message):
                index = len(self.originals)
                self.originals.append(copy.deepcopy(message))
                self.messages.append({**row, SOURCE: index})

    def unchanged(self, messages):
        """Receipt-time jitter is lost on restore; all other fields must match.

        Keep source ordinals and native compression flags in this comparison:
        equal prose alone does not prove an unchanged checkpoint.
        """
        return len(messages) == len(self.messages) and all(
            {key: value for key, value in after.items() if key != 'timestamp'}
            == {key: value for key, value in before.items() if key != 'timestamp'}
            for before, after in zip(self.messages, messages))

    def same_view(self, restored):
        """Whether a restored context is the native context it came from, row for row.

        ``unchanged`` compares upstream-shaped rows before the host's own post-processing,
        and two deterministic re-emissions defeated it every round (2026-09-23, cards
        t_998052 / t_9f10b6, 62 and 70 checkpoints of 14 MB each): a summary scaffold the
        engine re-emits without a source ordinal and before the host's fence, and an
        assistant row whose empty content it spells ``""`` where the replay spells ``[]``.
        Restoring resolves both; comparing the result with the originals asks the question
        that decides whether a checkpoint carries anything new.
        """
        return len(restored) == len(self.originals) and all(
            _plain(after) == _plain(before) for before, after in zip(self.originals, restored))

    def restore(self, messages, model=None):
        import copy

        from misaka.ai.types import validate_message

        restored, seen = [], set()
        for replay in messages:
            source = replay.get(SOURCE)
            before = self.messages[source] if type(source) is int and 0 <= source < len(self.messages) else None
            if SOURCE in replay and (before is None or source in seen):
                raise ValueError('Invalid or duplicated LCM replay source')
            if before is not None:
                seen.add(source)
                if replay.get('role') != before['role']:
                    raise ValueError('LCM changed the role of a source message')
                if all(_same_content(replay.get(key), before.get(key)) for key in
                       ('role', 'content', 'tool_calls', 'tool_call_id', 'tool_name')):
                    restored.append(copy.deepcopy(self.originals[source]))
                    continue
            role = replay.get('role')
            if before is not None and is_archive_role(role):
                role = 'user'
            if role not in {'user', 'assistant', 'tool'}:
                raise ValueError(f'Unsupported LCM replay role: {role}')
            original = self.originals[source] if before is not None else None
            if read_field(original, 'role') in {'user', 'assistant', 'toolResult', 'custom'}:
                if hasattr(original, 'model_dump'):
                    payload = original.model_dump(mode='json')
                elif dataclasses.is_dataclass(original):
                    payload = dataclasses.asdict(original)
                else:
                    payload = copy.deepcopy(original)
            else:
                payload = {'role': 'toolResult' if role == 'tool' else role,
                           'timestamp': int(float(replay.get('timestamp') or 0) * 1000)}
            content = replay.get('content')
            blocks = ([{'type': 'text', 'text': content}] if content else []) if isinstance(content, str) else list(content or [])
            native_blocks = []
            for block in blocks:
                block = copy.deepcopy(block)
                if block.get('type') == 'image_url':
                    url = block['image_url']['url']
                    header, sep, data = url.partition(';base64,')
                    if not sep or not header.startswith('data:'):
                        raise ValueError('LCM image replay is not a native data image')
                    block = {'type': 'image', 'mimeType': header[5:], 'data': data}
                native_blocks.append(block)
            if role == 'assistant':
                from misaka.ai.api._common import _empty_usage
                for call in replay.get('tool_calls') or []:
                    function = call['function']
                    arguments = function.get('arguments', '{}')
                    native_blocks.append({'type': 'toolCall', 'id': call['id'], 'name': function['name'],
                                          'arguments': json.loads(arguments) if isinstance(arguments, str) else arguments})
                for key, default in {'api': 'lcm', 'provider': 'lcm', 'model': 'lcm',
                                     'usage': _empty_usage(), 'stopReason': 'toolUse' if replay.get('tool_calls') else 'stop'}.items():
                    payload.setdefault(key, read_field(model, 'id' if key == 'model' else key, default)
                                       if key in {'api', 'provider', 'model'} else default)
            elif role == 'tool':
                payload.update(toolCallId=str(replay.get('tool_call_id') or ''),
                               toolName=str(replay.get('tool_name') or payload.get('toolName', '')))
                if before is None:
                    # The engine adds anonymous stubs. Recover only a unique call
                    # in the same adjacent batch, never an earlier turn's name.
                    owner = next((m for m in reversed(restored) if read_field(m, 'role') != 'toolResult'), None)
                    calls = [block for block in (read_field(owner, 'content') or [])
                             if read_field(block, 'type') == 'toolCall'
                             and read_field(block, 'id') == payload['toolCallId']]
                    if (read_field(owner, 'role') != 'assistant' or len(calls) != 1
                            or payload['toolName'] not in ('', read_field(calls[0], 'name'))):
                        raise ValueError('Unverified LCM tool stub identity')
                    payload['toolName'] = read_field(calls[0], 'name')
                    payload['details'] = {'misakaReplay': {'kind': 'placeholder'}}
                elif (payload['toolCallId'] != before.get('tool_call_id')
                      or payload['toolName'] != before.get('tool_name')):
                    raise ValueError('LCM changed tool result identity')
                payload.setdefault('isError', True)
            payload['content'] = content if role == 'user' and isinstance(content, str) else native_blocks
            if payload['role'] == 'custom':
                convertToLlm([payload])
                restored.append(payload)
            else:
                restored.append(validate_message(payload))
        return restored
