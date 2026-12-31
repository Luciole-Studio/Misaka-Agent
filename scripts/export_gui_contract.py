"""Run with --check in CI. The resulting fixture is portable between repositories."""

import argparse
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from misaka.serve.contracts import (
    API_MAJOR,
    Change,
    Hello,
    Interaction,
    LCMOperation,
    LCMPlan,
    LCMReceipt,
    LCMUsage,
    McpRegistryEntry,
    McpRegistryResponse,
    Receipt,
    ServiceCatalog,
    Snapshot,
    StdioMcpSpec,
    StdioMcpStatus,
    StoreCatalog,
    StoreInspectResult,
    ThemeCatalogResponse,
    ThemeContrastReport,
    ThemeImportResponse,
    ThemeModeAnchors,
    ThemePreviewResponse,
    ThemeRecord,
    WireModel,
)
from misaka.serve.service_catalog import catalog as service_catalog


class GuiContract(WireModel):
    hello: Hello
    snapshot: Snapshot
    receipt: Receipt
    interaction: Interaction
    change: Change
    lcmOperation: LCMOperation
    lcmPlan: LCMPlan
    lcmReceipt: LCMReceipt
    lcmUsage: LCMUsage
    serviceCatalog: ServiceCatalog
    storeCatalog: StoreCatalog
    storeInspect: StoreInspectResult
    mcpRegistry: McpRegistryResponse
    stdioMcpSpec: StdioMcpSpec
    stdioMcpStatus: StdioMcpStatus
    themeCatalog: ThemeCatalogResponse
    themePreview: ThemePreviewResponse
    themeImport: ThemeImportResponse


def documents() -> dict[str, dict]:
    """One frozen exchange per public type, free of local IDs, paths and keys."""
    sample = GuiContract(
        hello=Hello(
            apiMajors=[API_MAJOR],
            agentVersion="0.19.31",
            serverInstanceId="service_1",
            capabilities=[
                "events",
                "workspaces",
                "reading",
                "sessions",
                "setup",
                "research",
                "lcm",
            ],
        ),
        snapshot=Snapshot(
            id="session_1",
            workspaceId="workspace_1",
            ownerInstanceId="owner_1",
            revision=2,
            title="县志中的水灾",
            state="working",
            allowedActions=["abort"],
            messages=[
                {
                    "role": "user",
                    "text": "两份县志的记载有何不同？",
                    "sourceIds": ["source_1"],
                }
            ],
        ),
        receipt=Receipt(requestId="request_1", status="accepted"),
        interaction=Interaction(
            id="interaction_1",
            sessionId="session_1",
            workspaceId="workspace_1",
            ownerInstanceId="owner_1",
            revision=2,
            kind="question",
            expiresAt="2026-12-12T12:00:00Z",
            questions=[
                {
                    "header": "研究范围",
                    "question": "想先核对哪一项？",
                    "options": [{"label": "日期", "description": "比对记载的日月。"}],
                    "multiSelect": False,
                }
            ],
        ),
        change=Change(
            serverInstanceId="service_1",
            workspaceId="workspace_1",
            sequence=7,
            kind="interaction",
            objectId="session_1",
        ),
        lcmOperation=LCMOperation(
            id="lcm.backup",
            description="Create a timestamped SQLite backup of the existing LCM cache.",
            effect="write",
            permission="paired-session+confirmation",
            requiresConfirmation=True,
            requiresSession=False,
            executable=True,
            modelCalls="none",
            backup="the backup is the artifact",
            restore="stop LCM and restore the reported .sqlite3 file",
            parameters={"type": "object", "properties": {}, "additionalProperties": False},
        ),
        lcmPlan=LCMPlan(
            requestId="request_1",
            operation="lcm.backup",
            workspaceId="workspace_1",
            status="preview",
            readOnly=False,
            executable=True,
            permission="paired-session+confirmation",
            requiresConfirmation=True,
            modelCalls="none",
            calls=0,
            target="project_cache/lcm.db",
            impact="Creates one timestamped .sqlite3 file; existing backups are not replaced.",
            backup="the backup is the artifact",
            restore="stop LCM and restore the reported .sqlite3 file",
            data={"databaseExists": True, "databaseSize": 4096},
            planDigest="a" * 64,
            confirmation="b" * 64,
        ),
        lcmReceipt=LCMReceipt(
            requestId="request_1",
            operation="lcm.backup",
            workspaceId="workspace_1",
            status="completed",
            readOnly=False,
            planDigest="a" * 64,
            target="project_cache/lcm.db",
            modelCalls="none",
            calls=0,
            backupPath="project_cache/backups/lcm-20261215_120000.sqlite3",
            data={"ok": True, "backup_size": 4096},
        ),
        lcmUsage=LCMUsage(
            sessionId="session_1",
            workspaceId="workspace_1",
            recording="present",
            usage={
                "requests": 2,
                "reported": 1,
                "missing": 1,
                "sent_input_tokens": 100,
                "cache_miss_tokens": 40,
                "reasoning_tokens": None,
                "retrieval": {"hits": 3, "misses": 1, "citations": 2, "errors": 0, "events": 2},
                "citations": {"citations": 2, "lcm_citations": 2, "page_citations": 0, "events": 1},
                "compression": {"source_tokens": 500, "events": 1},
                "provider_confirmed": {
                    "requests": 1,
                    "tokens": 120,
                    "sent_input": 100,
                    "cache_miss": 40,
                    "reasoning": 0,
                    "reasoning_observed": 0,
                    "reasoning_missing": 1,
                    "priced_requests": 0,
                    "unpriced_requests": 1,
                    "estimated_cost_usd": None,
                },
            },
            contextRequests=[{
                "request_id": "logical_request_1",
                "purpose": "main",
                "network_attempts": 1,
                "payload": {"estimated_input": 95},
                "retrieval": {"hits": 3, "misses": 1, "citations": 2, "errors": 0, "events": 2},
            }],
            contextUsage=[{
                "purpose": "chat",
                "estimatedInput": 95,
                "reportedInput": 40,
                "reportedCacheRead": 60,
                "reportedCacheWrite": 0,
                "reportedOutput": 20,
                "reportedReasoning": None,
                "sentInput": 100,
                "cacheMiss": 40,
                "outputIncludesReasoning": True,
                "estimatedCostUsd": None,
            }],
            usageTrace={"requests": 2, "reported": 1, "missing": 1},
        ),
        serviceCatalog=service_catalog(),
        storeCatalog=StoreCatalog(
            items=[
                {
                    "id": "argument",
                    "name": "argument",
                    "title": "论证重建",
                    "description": "主张、前提和证据之间的对应关系",
                    "category": "文献阅读",
                    "source": "builtin",
                    "origin": "misaka-desktop",
                    "trustTier": "builtin",
                    "installed": True,
                    "enabled": True,
                    "version": "1.1",
                    "latest": "1.1",
                    "digest": "sha256:" + "a" * 64,
                }
            ],
            counts={
                "builtin": 8,
                "bundledOffline": 96,
                "bundledScripts": 43,
                "upstreamStubs": 1,
                "optionalTotal": 140,
                "installed": 1,
                "enabled": 1,
            },
            categories=["文献阅读"],
            localOnly=False,
            writeMode="forbid",
            scope={"workspaceId": "workspace_1", "role": "last_order", "storage": "core-role-skills"},
        ),
        storeInspect=StoreInspectResult(
            id="official/research/arxiv-brief",
            name="arxiv-brief",
            title="arxiv-brief",
            description="Summarize arXiv papers locally.",
            source="bundled",
            trustTier="bundled_offline",
            digest="sha256:" + "b" * 64,
            scanVerdict="safe",
            files=["SKILL.md"],
            preview="# arxiv-brief",
        ),
        mcpRegistry=McpRegistryResponse(
            templates=[
                McpRegistryEntry(
                    id="filesystem",
                    name="Filesystem (stdio)",
                    description="Browse local files via stdio MCP.",
                    transport="stdio",
                    category="本地工具",
                    offlineCompatible=True,
                    command="npx",
                    args=["-y", "@modelcontextprotocol/server-filesystem", "."],
                )
            ],
            servers=[],
            onlineBlocked=False,
            localOnly=False,
        ),
        stdioMcpSpec=StdioMcpSpec(
            name="Filesystem",
            account="default",
            command="npx",
            args=["-y", "@modelcontextprotocol/server-filesystem", "."],
            publicEnv={"LOG_LEVEL": "info"},
            secretEnvKeys=["GITHUB_TOKEN"],
            confirmDigest="c" * 64,
        ),
        stdioMcpStatus=StdioMcpStatus(state="running", pid=12345, stderr=""),
        themeCatalog=ThemeCatalogResponse(
            presets=[
                ThemeRecord(
                    id="classic",
                    label="经典默认",
                    group="builtin",
                    description="Misaka 默认瓷白与石墨深灰配色",
                    anchors={
                        "light": ThemeModeAnchors(bg="#ffffff", fg="#18181b", accent="#b12a55"),
                        "dark": ThemeModeAnchors(bg="#17181c", fg="#f3f4f6", accent="#cb3862"),
                    },
                    tokens={
                        "light": {"surface-0": "#ffffff", "text-main": "#18181b", "accent": "#b12a55"},
                        "dark": {"surface-0": "#17181c", "text-main": "#f3f4f6", "accent": "#cb3862"},
                    },
                    contrast={
                        "light": ThemeContrastReport(
                            textOnSurface0=17.4,
                            mutedOnSurface0=7.5,
                            accentOnSurface0=6.2,
                            onAccentOnAccent=6.2,
                            passed=True,
                        ),
                        "dark": ThemeContrastReport(
                            textOnSurface0=16.2,
                            mutedOnSurface0=8.9,
                            accentOnSurface0=4.5,
                            onAccentOnAccent=4.9,
                            passed=True,
                        ),
                    },
                )
            ],
            custom=[],
            totalPresets=16,
            maxCustom=50,
        ),
        themePreview=ThemePreviewResponse(
            mode="dark",
            anchors=ThemeModeAnchors(bg="#17181c", fg="#f3f4f6", accent="#cb3862"),
            tokens={"surface-0": "#17181c", "text-main": "#f3f4f6", "accent": "#cb3862"},
            contrast=ThemeContrastReport(
                textOnSurface0=16.2,
                mutedOnSurface0=8.9,
                accentOnSurface0=4.5,
                onAccentOnAccent=4.9,
                passed=True,
            ),
        ),
        themeImport=ThemeImportResponse(
            detectedFormat="ghostty",
            theme=ThemeRecord(
                id="tokyo-night-custom",
                label="Tokyo Night",
                group="custom",
                description="Imported from Ghostty theme",
                sourceFormat="ghostty",
                anchors={
                    "light": ThemeModeAnchors(bg="#e6e7ed", fg="#2c324a", accent="#2959aa"),
                    "dark": ThemeModeAnchors(bg="#1a1b26", fg="#c0caf5", accent="#7aa2f7"),
                },
                tokens={
                    "light": {"surface-0": "#e6e7ed", "text-main": "#2c324a", "accent": "#2959aa"},
                    "dark": {"surface-0": "#1a1b26", "text-main": "#c0caf5", "accent": "#7aa2f7"},
                },
                contrast={
                    "light": ThemeContrastReport(
                        textOnSurface0=10.5,
                        mutedOnSurface0=5.1,
                        accentOnSurface0=5.4,
                        onAccentOnAccent=6.7,
                        passed=True,
                    ),
                    "dark": ThemeContrastReport(
                        textOnSurface0=11.1,
                        mutedOnSurface0=5.8,
                        accentOnSurface0=6.9,
                        onAccentOnAccent=7.5,
                        passed=True,
                    ),
                },
            ),
            saved=False,
        ),
    )
    return {
        "schema.json": {
            "$schema": "https://json-schema.org/draft/2020-12/schema",
            **GuiContract.model_json_schema(),
        },
        "examples.json": sample.model_dump(mode="json"),
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--check", action="store_true")
    args = parser.parse_args()
    output = ROOT / "contracts" / "gui" / f"v{API_MAJOR}"
    for name, data in documents().items():
        filename = output / name
        content = json.dumps(data, ensure_ascii=False, indent=2, sort_keys=True) + "\n"
        if args.check:
            if not filename.exists() or filename.read_text(encoding="utf-8") != content:
                raise SystemExit(f"Stale GUI contract. Run {Path(__file__).name}")
        else:
            output.mkdir(parents=True, exist_ok=True)
            filename.write_text(content, encoding="utf-8", newline="\n")


if __name__ == "__main__":
    main()
