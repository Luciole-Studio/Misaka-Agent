"""Stable source numbers within one approved plan.

Legacy single-source cards use integer page keys. For a set of documents the
internal key is the same source:page pair as in the citation, so independently
selected pages can survive a JSON round trip without renumbering.
"""
from __future__ import annotations


def materials(run):
    return run.get("materials") or [run]


def key(run, number, page):
    if number == 1 and len(materials(run)) == 1:
        return page
    return f"{number}:{page}"


def marker(k):
    return f"1:{k}" if isinstance(k, int) else k


def address(k):
    if isinstance(k, int):
        return 1, k
    number, page = k.split(":")
    return int(number), int(page)


def locate(run, source_id, page):
    grants = materials(run)
    if source_id is None:
        if len(grants) > 1:
            raise ValueError("请指定出处所属的材料。")
        return page
    for number, item in enumerate(grants, 1):
        if item["sourceId"] == source_id:
            return key(run, number, page)
    raise ValueError("该材料不在本次研究授权范围内。")


def location(run, k):
    number, page = address(k)
    item = materials(run)[number - 1]
    return {"sourceId": item["sourceId"], "sourceNumber": number, "page": page}


def selected(run, row):
    return locate(run, row.get("sourceId"), row["page"])


def first_pages(pages):
    """The first four pages of each work, even if one work fills the card."""
    counts, first = {}, []
    for k in pages:
        number, _ = address(k)
        counts[number] = counts.get(number, 0) + 1
        if counts[number] <= 4:
            first.append(k)
    return first
