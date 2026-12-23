"""Public commands for an edition-scoped research desk."""
from __future__ import annotations

from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, PrivateAttr, TypeAdapter

from misaka.serve.contracts import Identifier
from misaka.serve.generation import Settings


class Command(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid")
    requestId: Identifier
    revision: int = Field(ge=0)


class Sample(Command):
    action: Literal["sample"]


class Privacy(Command):
    action: Literal["privacy"]
    sourceId: Identifier
    localOnly: bool


class Note(Command):
    action: Literal["note"]
    noteId: Identifier | None = None
    sourceId: Identifier
    page: int = Field(ge=1)
    quote: str = Field(max_length=8000)
    text: str = Field(default="", max_length=16000)
    question: str = Field(default="", max_length=4000)


class Choice(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid")
    noteId: Identifier
    noteVersion: int | None = Field(default=None, ge=1)
    part: Literal["question", "text"]
    value: str = Field(min_length=1, max_length=4000)


class ReadingSelection(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid")
    readingId: Identifier
    revision: int = Field(ge=0)
    nodeId: Identifier
    sectionIndex: int = Field(ge=0)
    value: str = Field(min_length=1, max_length=4000)


class PageSpan(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    first: int = Field(ge=1)
    last: int = Field(ge=1)


class MaterialGrant(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    sourceId: Identifier
    ranges: list[PageSpan] = Field(min_length=1, max_length=32)


class Inquiry(Command):
    sourceId: Identifier | None = None
    action: Literal["ask"]
    runId: Identifier
    by: Identifier
    question: str = Field(min_length=1, max_length=1000)
    page: int = Field(ge=1)


class Plan(Command):
    engine: Literal["native"] | None = None
    planApproval: bool = True
    derivedFrom: Identifier | None = None
    outputLanguage: Literal["zh-CN", "en", "ja"] | None = None
    generationSettings: Settings | None = None
    rolesGeneration: dict[Identifier, Settings] = Field(default_factory=dict, max_length=4)
    _resolved: dict = PrivateAttr(default_factory=dict)
    _by_stage: dict = PrivateAttr(default_factory=dict)
    _verifiedModels: dict = PrivateAttr(default_factory=dict)
    allowSupplement: bool = True
    planVersion: Literal[1] | None = None
    materials: list[MaterialGrant] | None = Field(default=None, min_length=1, max_length=12)
    replacesRunId: Identifier | None = None
    method: dict | None = None
    ranges: list[PageSpan] | None = Field(default=None, min_length=1, max_length=32)
    action: Literal["plan"]
    sourceId: Identifier
    first: int = Field(ge=1)
    last: int = Field(ge=1)
    question: str = Field(min_length=1, max_length=4000)
    topic: str = Field(default="", max_length=1000)
    mode: Literal["standard", "deep"]
    members: list[Identifier] = Field(max_length=3)
    memberModels: dict[Identifier, Identifier] = Field(default_factory=dict)
    independent: bool
    twoReaders: bool = False
    differentModels: bool = False
    practice: bool
    model: Identifier
    limit: int = Field(ge=0, le=5000)
    chosen: list[Choice] = Field(default_factory=list, max_length=12)
    readingSelections: list[ReadingSelection] = Field(default_factory=list, max_length=12)


class ProposeExtension(Command):
    action: Literal["proposeExtension"]
    runId: Identifier
    planVersion: int = Field(ge=1)
    sourceId: Identifier
    by: Identifier
    page: int = Field(ge=1)
    question: str = Field(min_length=1, max_length=1000)


class DecideExtension(Command):
    action: Literal["decideExtension"]
    runId: Identifier
    planVersion: int = Field(ge=1)
    proposalId: Identifier
    accept: bool


class Decline(Command):
    action: Literal["declineSupplement"]
    runId: Identifier


class Control(Command):
    planVersion: int | None = Field(default=None, gt=0)
    action: Literal["approve", "resume", "resumeOnOpen", "stop", "revoke", "close"]
    runId: Identifier


class EvidenceCheck(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid")
    sourceId: Identifier | None = None
    paragraphId: Identifier
    page: int = Field(ge=1)
    quote: str = Field(min_length=1, max_length=8000)
    start: int | None = Field(default=None, ge=0)
    relation: Literal["support", "contradict", "indirect", "same_source", "pending"]
    reason: str = Field(min_length=1, max_length=4000)


class IssueCheck(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid")
    index: int = Field(ge=1)
    decision: Literal["修订", "保留", "暂不采纳", "待核"]
    reason: str = Field(min_length=1, max_length=4000)


class Revision(Command):
    action: Literal["revise", "adopt", "reread", "draft", "discardDraft", "propose", "accept", "dismiss"]
    runId: Identifier
    version: int = Field(gt=0)
    body: str | None = Field(default=None, min_length=1, max_length=120000)
    review: str = Field(default="", max_length=4000)
    paragraphId: Identifier | None = None
    proposalId: Identifier | None = None
    draftId: Identifier | None = None
    by: Identifier = "作者"
    checks: list[EvidenceCheck] = Field(default_factory=list, max_length=500)
    issueChecks: list[IssueCheck] = Field(default_factory=list, max_length=100)


class Export(BaseModel):
    sourcePack: bool = False
    model_config = ConfigDict(strict=True, extra="forbid")
    revision: int = Field(ge=0)
    runId: Identifier
    version: int = Field(gt=0)


parse = TypeAdapter(Annotated[Sample | Privacy | Note | Plan | Decline | ProposeExtension | DecideExtension | Control | Inquiry | Revision, Field(discriminator="action")])
