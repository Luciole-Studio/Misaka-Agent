"""Versioned, non-executable study methods distributed with the paired client."""

from __future__ import annotations

import hashlib
from dataclasses import dataclass

from starlette.exceptions import HTTPException

from misaka.core.skills.vendor.skills_hub_install import bundle_content_hash
from misaka.core.skills.vendor.skills_hub_models import SkillBundle


@dataclass(frozen=True)
class Method:
    title: str
    category: str
    inputs: str
    result: str
    example: str
    instruction: str
    revision: str

    def bundle(self, key: str, version: str) -> SkillBundle:
        if version not in VERSIONS:
            raise HTTPException(400, "没有此方法版本，请重新查看目录。")
        body = self.instruction + (self.revision if version == LATEST else "")
        text = f"# {self.title}\n{body}\n只用本步已获准的材料，按原定任务格式提交，不足之处明确列出。"
        return SkillBundle(
            name=key,
            files={"SKILL.md": text},
            source="misaka-desktop",
            identifier=f"misaka-desktop/{key}@{version}",
            trust_level="builtin",
        )


VERSIONS = ("1.0", "1.1")
LATEST = VERSIONS[-1]
METHODS = {
    "argument": Method(
        "论证重建",
        "文献阅读",
        "论文、专著章节",
        "主张、前提和证据之间的对应关系",
        "作者从地方经验推导普遍结论时，增加了哪些前提？",
        "从原文重建中心主张、分论点和各自的证据。分别给出作者明说的前提和读者需要补足的推断，标明出处。",
        "逐步检查推理是否跨越了材料的时间、人群或概念边界，并指出一个会改变结论的缺环。",
    ),
    "symptomatic": Method(
        "症候阅读",
        "文献阅读",
        "叙事材料、制度文本",
        "预设、缺席对象和可检验的新问题",
        "统计表中的家庭定义可能排除了谁？",
        "先说明材料试图回答的问题，再从用词、分类和例外中找出未被充分记录的对象。区分缺席、未见和明确排除。",
        "为同一处沉默提出两个可区分的解释，指出需要哪条原文来裁决，避免由缺席直接推断动机。",
    ),
    "sources": Method(
        "史料互证",
        "历史研究",
        "档案、方志和记载",
        "事件、时间、口径及冲突对照",
        "两份县志写的是同一天的水灾吗？",
        "按来源分别列出事件、时间、地点、观察对象和原句出处。比较共同事实与冲突，不凭年代相近合并事件。",
        "追踪转引链，标记同源记载，区分独立旁证与重复叙述，并指出还需要的校验材料。",
    ),
    "literature": Method(
        "多文献比较",
        "文献综述",
        "多篇论文或研究报告",
        "研究问题、方法、材料与局限对照",
        "两篇论文为什么对同一政策给出不同结论？",
        "按文献对照研究问题、对象、方法、关键结果、样本与局限，并逐项给出出处。缺失项留待核。",
        "只比较口径可比的结果，区分由研究设计差异和由事实冲突产生的分歧。",
    ),
    "theory": Method(
        "多理论解释",
        "理论分析",
        "同一现象的材料和理论文本",
        "竞争性解释与可区分的观察",
        "制度激励和身份认同分别能解释哪些行为？",
        "用不同理论重述同一待解释现象。列出各自的作用机制、假设与材料支撑，标明理论出处。",
        "寻找能使两种解释得出不同预期的观察，写出需要补充的证据及可能的改判条件。",
    ),
    "numbers": Method(
        "数据与口径核对",
        "定量研究",
        "数字、表格及附注",
        "样本、单位、分母与复算记录",
        "百分比只适用于登记者，还是适用于全体？",
        "核对样本、时间、单位、纳入规则、分子和分母，列出数字来源、算式、符号和精度。缺少分母时保留未知。",
        "对照表头、脚注和排除规则，分别说明样本统计量和总体推断的成立条件。未经执行的计算标作待复算。",
    ),
    "claims": Method(
        "引文与论断核查",
        "学术写作",
        "论断及原始材料",
        "缺引、支持程度和过度概括",
        "这段引文能否支持作者所说的必然关系？",
        "逐句对照判断、引文和上下文。分开标明定位、直接支持、反证、转引和缺引。页码正确仅证明位置。",
        "特别核对同页相反句、否定词与适用条件。为过度概括给出保留原意的最小修改建议。",
    ),
    "review": Method(
        "批判性复核",
        "研究审阅",
        "候选判断、证据和异议",
        "影响结论的异议与最小补查建议",
        "哪条反例足以改变文章的核心结论？",
        "优先尝试反驳核心判断。对每条异议说明证据、受影响结论、最小复核办法与可能的修订。允许无新发现。",
        "合并同一争点的重复理由，保留各自证据出处。区分必须修正的错误和可以留待后续研究的问题。",
    ),
}


def package(key, version):
    item = METHODS.get(key)
    if item is None:
        raise HTTPException(400, "请选择内置研究方法。")
    bundle = item.bundle(key, version)
    return item, bundle.files["SKILL.md"], bundle_content_hash(bundle)


def catalog():
    out = []
    for key, item in METHODS.items():
        hashes = {v: package(key, v)[2] for v in VERSIONS}
        out.append({"id": key, **vars(item), "latest": LATEST, "hashes": hashes})
    return out


def release_digest():
    h = hashlib.sha256()
    for key, item in METHODS.items():
        for version in VERSIONS:
            bundle = item.bundle(key, version)
            h.update(
                (bundle.identifier + "\0" + bundle.files["SKILL.md"] + "\0").encode()
            )
    return h.hexdigest()
