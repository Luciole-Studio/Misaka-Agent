"""Navigate the frozen study through the existing document commands."""
from __future__ import annotations

from itertools import groupby
from pathlib import Path

from misaka.core.documents import index as corpus
from misaka.core.platform.prompt_guard import untrusted
from misaka.core.research import source_view
from misaka.core.research.desk import MAX_PAGE

DOC = "sources.md"


def catalog(pages, query=""):
    rows = []
    for _, group in groupby(pages, key=lambda p: p.source):
        chunk = list(group)
        first, last = chunk[0], chunk[-1]
        if not query or query.casefold() in (DOC + " " + first.name).casefold():
            rows.append(f"{DOC} p{first.index}-{last.index} {first.name} · cite {first.label} to {last.label}")
    return "\n".join(rows)


def _match(page, phrase):
    if not phrase.strip():
        return None
    pos = page.text.find(phrase)
    if pos >= 0:
        return pos, pos + len(phrase), corpus.MATCH_LITERAL
    folded = corpus.normalize_for_quote_match(phrase)
    if folded:
        return corpus._locate_match(page.text, folded, corpus.normalize_for_quote_match(phrase, fold_kana=False))
    return None


def _line(page, pos):
    return page.start + page.text.count("\n", 0, pos)


def _read(pages, params):
    if params.node or params.offset < 0 or (params.ranges and (params.pages or params.offset)):
        raise ValueError("Use authorized file pages or ranges. Use offset with a single page selection.")
    selected = {}
    for span in params.ranges or [params.pages or f"1-{len(pages)}"]:
        first, _, last = span.partition("-")
        if not first.isdecimal() or not (last or first).isdecimal():
            raise ValueError("Use pages such as 1 or 2-4.")
        a, b = int(first), int(last or first)
        if not 1 <= a <= b <= len(pages):
            raise ValueError(f"Choose a page between 1 and {len(pages)} in sources.md.")
        for i in range(a, b + 1):
            selected[i] = pages[i - 1]

    lines, spans = [], []
    # Honor explicit batches of selected pages. Bare reads and single-page
    # offsets retain their smaller, predictable window and continuation cursor.
    requested = len(selected) if params.pages or params.ranges else 1
    remaining = MAX_PAGE * min(3, requested)
    for index, page in selected.items():
        skip = params.offset if not lines else 0
        if skip and skip >= len(page.text):
            raise ValueError("Offset exceeds this page.")
        if lines and len(page.text) > remaining:
            lines.append(f"Continue with doc_read(doc_id='sources.md', pages='{index}').")
            break
        body = page.text[skip:skip+remaining]
        lines.append(f"p{index} {page.label} sources.md#L{page.start}-L{page.end}\n{body}")
        spans.append((index, skip, skip + len(body)))
        remaining -= len(body)
        if skip + len(body) < len(page.text):
            lines.append(f"Continue with doc_read(doc_id='sources.md', pages='{index}', offset={skip+len(body)}).")
            break
    return "\n\n".join(lines), spans


def render(root, tool, params):
    """No page is fetched from outside the verified run, even on a failed lookup."""
    view = source_view.load(Path(root))
    if not view or not view.pages:
        return "No verified page catalog. Check the study grant or read the authorized sources.md.", []
    pages = view.pages
    if getattr(params, "doc_id", "") not in ("", DOC):
        return "The study document ID is sources.md. Use doc_list for its page map.", []
    lines, spans = [], []
    if tool == "doc_list":
        if names := catalog(pages, params.query):
            lines.append(names)
    elif tool == "doc_outline":
        lines = [f"p{p.index} {p.label} {p.name} · {' '.join(p.text[:90].split())}" for p in pages]
    elif tool == "doc_read":
        content, spans = _read(pages, params)
        lines.append(content)
    elif tool == "doc_find":
        terms = list(dict.fromkeys(q for q in [params.query, *params.queries] if q.strip()))
        if not terms or len(terms) > 24 or any(len(q) > 512 for q in terms):
            raise ValueError("Supply 1 to 24 phrases of at most 512 characters.")
        if params.start_page > len(pages):
            raise ValueError("The requested file page is outside the approved material.")
        used = 0
        for p in pages[params.start_page-1:]:
            group = []
            for term in terms:
                hit = _match(p, term)
                if hit:
                    start, end, match = hit
                    snippet = " ".join(p.text[max(0, start-28):end+48].split())
                    group.append(f"p{p.index} {p.label} sources.md#L{_line(p,start)} {match} · {snippet[:170]}")
            used += sum(len(line.encode("utf-8")) + 1 for line in group)
            if used > 8192 and lines:
                note = f"\nPartial results. Repeat the same doc_find with start_page={p.index}."
                return untrusted(DOC, "\n".join(lines)) + note, []
            lines.extend(group)
    elif tool == "doc_verify":
        for p in sorted(pages, key=lambda p: p.index != params.page):
            hit = _match(p, params.quote)
            if hit:
                start, end, match = hit
                digest = corpus.claim_hash(DOC, p.index, start, p.text[start:end])
                if params.page and params.page != p.index:
                    lines.append("Found on a different page.")
                lines.append(f"p{p.index} {p.label} sources.md#L{_line(p,start)}-L{_line(p,end-1)} "
                             f"offset {start} · {match} · claim_hash {digest}")
                break
    if not lines:
        return "No matches in the authorized pages.", []
    if tool == "doc_outline":
        from misaka.core.tools.truncate import TruncationOptions, truncateHead

        cut = truncateHead("\n".join(lines), TruncationOptions(maxLines=len(lines), maxBytes=32768))
        if cut.truncated:
            return untrusted(DOC, cut.content) + "\nPartial results. Narrow the search or read by page.", []
    return untrusted(DOC, "\n".join(lines)), spans
