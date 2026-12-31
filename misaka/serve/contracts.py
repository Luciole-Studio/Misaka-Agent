"""Public, versioned wire shapes shared with the desktop and browser clients."""

from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, PositiveInt

Identifier = Annotated[str, Field(min_length=1, max_length=256)]
API_MAJOR = 1


class WireModel(BaseModel):
    """Serialize only the declared, public fields. Readers tolerate additions."""

    model_config = ConfigDict(strict=True, extra="ignore")


class Hello(WireModel):
    apiMajors: list[PositiveInt] = Field(min_length=1)
    serverInstanceId: Identifier
    agentVersion: str
    capabilities: list[str]


class Message(WireModel):
    role: Literal["user", "assistant"]
    text: str
    sourceIds: list[Identifier] = Field(default_factory=list)


class Snapshot(WireModel):
    id: Identifier
    workspaceId: Identifier
    ownerInstanceId: Identifier
    revision: int = Field(ge=0)
    title: str
    state: Literal["idle", "working", "error", "paused"]
    allowedActions: list[str]
    messages: list[Message]
    preview: str = ""
    error: str = ""


class Receipt(WireModel):
    requestId: Identifier
    status: Literal["accepted", "completed", "rejected", "unknown"]


class Option(WireModel):
    label: str
    description: str


class Question(WireModel):
    header: str
    question: str
    options: list[Option]
    multiSelect: bool


class Interaction(WireModel):
    id: Identifier
    sessionId: Identifier
    workspaceId: Identifier
    ownerInstanceId: Identifier
    revision: int = Field(ge=0)
    kind: Literal["question", "projectTrust"]
    questions: list[Question]
    expiresAt: str


class Change(WireModel):
    serverInstanceId: Identifier
    workspaceId: Identifier
    sequence: int = Field(ge=0)
    kind: str
    objectId: str


class LCMOperation(WireModel):
    id: Identifier
    description: str
    effect: Literal["read", "write"]
    permission: str
    requiresConfirmation: bool
    requiresSession: bool
    executable: bool
    modelCalls: Literal["none", "on-execute"]
    backup: str
    restore: str
    parameters: dict


class LCMPlan(WireModel):
    requestId: Identifier
    operation: Identifier
    workspaceId: Identifier
    sessionId: Identifier | None = None
    status: Literal["completed", "preview"]
    readOnly: bool
    executable: bool
    permission: str
    requiresConfirmation: bool
    modelCalls: Literal["none", "on-execute"]
    calls: int | None
    target: str
    impact: str
    backup: str
    restore: str
    data: dict
    planDigest: str | None = None
    confirmation: str | None = None


class LCMReceipt(WireModel):
    requestId: Identifier
    operation: Identifier
    workspaceId: Identifier
    sessionId: Identifier | None = None
    status: Literal["completed", "rejected", "unknown"]
    readOnly: bool
    planDigest: str
    target: str
    modelCalls: Literal["none", "on-execute"]
    calls: int | None
    backupPath: str | None = None
    data: dict


class LCMUsage(WireModel):
    sessionId: Identifier
    workspaceId: Identifier
    recording: Literal["present", "incomplete", "unavailable"]
    usage: dict
    contextRequests: list[dict]
    contextUsage: list[dict] | None = None
    usageTrace: dict | None = None


class ParameterSpec(WireModel):
    name: str
    type: Literal["string", "integer", "boolean", "object", "array"]
    required: bool = False
    secret: bool = False
    description: str = ""
    choices: list[str] = Field(default_factory=list)


class CostSpec(WireModel):
    billing: Literal["none", "local", "provider", "subscription"]
    confirmation: bool
    note: str = ""


class OperationSpec(WireModel):
    id: str
    service: Literal["web", "mcp"]
    parameters: list[ParameterSpec]
    permission: Literal[
        "local-read", "local-write", "external-read", "external-write", "oauth", "restricted"
    ]
    cost: CostSpec
    recipients: list[str]
    guiPath: str
    executionMode: Literal["read", "preview-confirm", "confirmed-receipt", "oauth", "interactive", "restricted"]
    recovery: str
    status: Literal["supported", "restricted"]


class ProviderCapability(WireModel):
    id: Literal["github", "notion", "obsidian", "zotero", "folder", "generic"]
    accounts: list[str]
    tools: list[str]
    defaultAccess: Literal["read-only"]
    writeApproval: bool
    offline: Literal["local-only", "unavailable"]
    credentialStorage: Literal["system-vault", "local-reference", "none"]
    recovery: str


class CoverageSpec(WireModel):
    total: int = Field(ge=0)
    supported: int = Field(ge=0)
    restricted: int = Field(ge=0)
    read: int = Field(ge=0)
    write: int = Field(ge=0)


class ServiceCatalog(WireModel):
    web: list[OperationSpec]
    mcp: list[OperationSpec]
    providers: list[ProviderCapability]
    coverage: dict[str, CoverageSpec]
    defaultAccess: Literal["read-only"]
    writeFlow: list[str]
    unknownResultPolicy: str


class StoreCounts(WireModel):
    builtin: int = Field(ge=0)
    bundledOffline: int = Field(ge=0)
    bundledScripts: int = Field(ge=0)
    upstreamStubs: int = Field(ge=0)
    optionalTotal: int = Field(ge=0)
    installed: int = Field(ge=0)
    enabled: int = Field(ge=0)


class StoreScope(WireModel):
    workspaceId: str
    role: str
    storage: str


class StoreItem(WireModel):
    id: str
    name: str
    title: str
    description: str
    category: str
    source: Literal["builtin", "bundled", "community"]
    origin: str
    repo: str = ""
    tags: list[str] = Field(default_factory=list)
    trustTier: Literal[
        "builtin",
        "bundled_offline",
        "community_text_only",
        "community_privileged",
        "blocked",
    ]
    hasScripts: bool = False
    scriptFiles: list[str] = Field(default_factory=list)
    scriptNotice: str = ""
    requiresTrustConfirm: bool = False
    isUpstreamStub: bool = False
    requires: list[str] = Field(default_factory=list)
    installed: bool = False
    enabled: bool = False
    role: str = ""
    version: str = ""
    latest: str = ""
    digest: str = ""
    inputs: str = ""
    example: str = ""
    previous: str | None = None


class StoreCatalog(WireModel):
    items: list[StoreItem]
    counts: StoreCounts
    categories: list[str]
    localOnly: bool
    writeMode: str
    scope: StoreScope


class StoreFinding(WireModel):
    patternId: str
    severity: str
    category: str
    file: str
    line: int = Field(ge=0)
    description: str


class StoreInspectResult(WireModel):
    id: str
    name: str
    title: str
    description: str
    source: Literal["builtin", "bundled", "community"]
    trustTier: Literal[
        "builtin",
        "bundled_offline",
        "community_text_only",
        "community_privileged",
        "blocked",
    ]
    digest: str
    scanVerdict: str
    scanSummary: str = ""
    findings: list[StoreFinding] = Field(default_factory=list)
    files: list[str] = Field(default_factory=list)
    hasScripts: bool = False
    scriptFiles: list[str] = Field(default_factory=list)
    scriptNotice: str = ""
    requiresTrustConfirm: bool = False
    isUpstreamStub: bool = False
    preview: str = ""
    requires: list[str] = Field(default_factory=list)


class McpEnvField(WireModel):
    key: str
    label: str
    secret: bool = False


class McpRegistryEntry(WireModel):
    id: str
    name: str
    description: str
    transport: Literal["local", "streamable-http", "stdio"]
    category: str = ""
    version: str = ""
    offlineCompatible: bool = False
    offlineNote: str = ""
    url: str = ""
    command: str = ""
    args: list[str] = Field(default_factory=list)
    envFields: list[McpEnvField] = Field(default_factory=list)


class McpRegistryResponse(WireModel):
    templates: list[McpRegistryEntry]
    servers: list[McpRegistryEntry]
    onlineBlocked: bool
    localOnly: bool
    remoteError: str = ""


class StdioMcpSpec(WireModel):
    name: str
    account: str
    command: str
    args: list[str] = Field(default_factory=list)
    cwd: str | None = None
    publicEnv: dict[str, str] = Field(default_factory=dict)
    secretEnvKeys: list[str] = Field(default_factory=list)
    confirmDigest: str
    offlineNote: str = ""


class StdioMcpStatus(WireModel):
    state: Literal["running", "stopped", "crashed"]
    pid: int | None = None
    stderr: str = ""
    startedAt: float | None = None
    lastError: str = ""


class ThemeContrastReport(WireModel):
    textOnSurface0: float
    mutedOnSurface0: float
    accentOnSurface0: float
    onAccentOnAccent: float
    passed: bool
    warnings: list[str] = Field(default_factory=list)


class ThemeModeAnchors(WireModel):
    bg: str
    fg: str
    accent: str
    surface: str | None = None
    sidebar: str | None = None
    success: str | None = None
    warning: str | None = None
    danger: str | None = None
    info: str | None = None


class ThemeRecord(WireModel):
    id: str
    label: str
    group: Literal["builtin", "community", "custom"]
    description: str = ""
    uiFont: str = "system"
    codeFont: str = "mono"
    sourceFormat: str = "misaka-v1"
    anchors: dict[Literal["light", "dark"], ThemeModeAnchors]
    tokens: dict[Literal["light", "dark"], dict[str, str]]
    contrast: dict[Literal["light", "dark"], ThemeContrastReport]


class ThemeCatalogResponse(WireModel):
    presets: list[ThemeRecord]
    custom: list[ThemeRecord]
    totalPresets: int = Field(ge=0)
    maxCustom: int = Field(ge=1)


class ThemePreviewResponse(WireModel):
    mode: Literal["light", "dark"]
    anchors: ThemeModeAnchors
    tokens: dict[str, str]
    contrast: ThemeContrastReport


class ThemeImportResponse(WireModel):
    detectedFormat: Literal["misaka-v1", "dsh-json", "ghostty"]
    theme: ThemeRecord
    saved: bool
