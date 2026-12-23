from misaka.core.research import desk_evidence as evidence


def test_markdown_is_not_an_extra_claim():
    text = ("### 1. 谁在谈借款？\n**关于借款的谈论者：**\n"
            "1. 林丹太太（Mrs. Linde）听到解释 [1:1]。\n"
            "2. 这是另一条没有引文的事实。")
    claims = evidence._claims({}, {"id":"p1","text":text,"start":10})
    assert len(claims) == 2
    first, second = claims
    assert first["pages"] and not second["pages"]
    assert "林丹太太" in first["text"] and "没有引文" in second["text"]
    for claim in claims:
        assert text[claim["start"]-10:claim["end"]-10] == claim["text"]


def test_plain_claims_keep_their_own_sources():
    text = "学校于 1926 年开学。商会接办已有学校 [1:1]。"
    claims = evidence._claims({}, {"id":"p2","text":text,"start":0})
    assert len(claims) == 2
    assert not claims[0]["pages"] and claims[1]["pages"]
