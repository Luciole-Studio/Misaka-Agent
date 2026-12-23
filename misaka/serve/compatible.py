"""Declarative OpenAI-compatible destinations, with isolated identities per configuration."""
from __future__ import annotations

import hashlib
import json
import re
from typing import Literal
from urllib.parse import urlsplit

from pydantic import BaseModel, ConfigDict, Field, model_validator
from starlette.exceptions import HTTPException

from misaka.config import current_config, home
from misaka.core.model_config import ModelsConfigSchema
from misaka.core.settings_manager import FileSettingsStorage


class Destination(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, str_strip_whitespace=True)
    name: str = Field(min_length=1, max_length=64, pattern=r"^[^\x00-\x1f\x7f]+$")
    baseUrl: str = Field(min_length=1, max_length=512)
    model: str = Field(pattern=r"^[A-Za-z0-9_][a-zA-Z0-9_./:@+-]{0,159}$")
    contextWindow: int = Field(ge=1024, le=100_000_000)
    maxOutput: int = Field(ge=1, le=10_000_000)
    supportsEffort: bool = False
    localWithoutKey: bool = False

    @model_validator(mode="after")
    def validate_gateway(self):
        url = urlsplit(self.baseUrl)
        local = url.hostname in {"localhost", "127.0.0.1", "::1"}
        if (not url.hostname or url.username is not None or url.password is not None
                or not re.fullmatch(r"[A-Za-z0-9.:[\]-]+", url.netloc)
                or not re.fullmatch(r"[A-Za-z0-9._/-]*", url.path)
                or ".." in url.path or "?" in self.baseUrl or "#" in self.baseUrl
                or url.port == 0 or self.maxOutput >= self.contextWindow
                or not (url.scheme == "https" or local and url.scheme == "http")
                or self.localWithoutKey and not local):
            raise ValueError("Invalid model destination")
        self.baseUrl = self.baseUrl.rstrip("/")
        return self

    def entry(self):
        definition = {"id": self.model, "name": self.model, "input": ["text"],
                      "contextWindow": self.contextWindow, "maxTokens": self.maxOutput,
                      "reasoning": self.supportsEffort}
        if self.supportsEffort:
            definition["thinkingLevelMap"] = {"off": None, "minimal": None}
        result = {"name": self.name, "baseUrl": self.baseUrl, "api": "openai-completions",
                  "models": [definition], "compat": {"supportsReasoningEffort": self.supportsEffort}}
        if self.localWithoutKey:
            result["apiKey"] = "local-only"
        return result


class Change(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    action: Literal["register", "remove"]
    destination: Destination | None = None
    provider: str | None = Field(default=None, pattern=r"^desktop-[a-f0-9]{24}$")


def identity(entry):
    source = json.dumps(entry, ensure_ascii=False, sort_keys=True).encode()
    return "desktop-" + hashlib.sha256(source).hexdigest()[:24]


def edit(change, status):
    path = home.path("models")
    if path.resolve() != path.absolute() or (path.exists() and (not path.is_file() or path.stat().st_nlink != 1)):
        raise HTTPException(409, "请先检查模型配置目录。")
    selected = None

    def merge(content):
        nonlocal selected
        config = json.loads(content) if content is not None else {"providers": {}}
        ModelsConfigSchema.model_validate(config)
        providers = config["providers"]
        if change.action == "register" and change.destination and not change.provider:
            entry = change.destination.entry()
            selected = identity(entry)
            if selected in providers and providers[selected] != entry:
                raise HTTPException(409, "已有同名配置，请重新核对接收地址。")
            providers[selected] = entry
        elif change.action == "remove" and change.provider and not change.destination:
            pid = change.provider
            if pid != identity(providers.get(pid)):
                raise HTTPException(409, "服务配置已变化，请重新核对。")
            if current_config()["provider"] == pid or any(p.id == pid and p.credentialRevision for p in status.providers):
                raise HTTPException(409, "请先切换默认模型并移除这项服务保存的密钥。")
            del providers[pid]
        else:
            raise HTTPException(400, "请核对服务信息。")
        ModelsConfigSchema.model_validate(config)
        return json.dumps(config, ensure_ascii=False, indent=2)

    store = FileSettingsStorage(str(home.home()), str(home.home()))
    store.globalSettingsPath = str(path)
    store.withLock("global", merge)
    return selected
