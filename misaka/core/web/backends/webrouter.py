"""Keyless web search through the optional ``webrouter`` package.

WebRouter (https://github.com/Nimbleway/webrouter, Apache-2.0) is a Python library that
puts one search call in front of several keyless backends and moves to the next one when a
backend fails or returns nothing. Like ``ddgs``, it is an optional dependency
(``pip install "misaka[webrouter]"``): :meth:`WebRouterWebSearchProvider.is_available`
reflects whether it is importable, and the provider is used only when a backend setting
names it, never by autodetect.

The router is built with ``use_environment=False``, so it reads none of the credentials in
the environment: every search goes out keyless and nothing is billed to anyone's account.
"""

from __future__ import annotations

import asyncio
import logging
import threading
import weakref
from typing import Any

from misaka.core.web.accounting import account_call
from misaka.core.web.config import provider_selected
from misaka.core.web.provider import WebSearchProvider
from misaka.core.web.timeouts import operation_seconds

logger = logging.getLogger(__name__)

# One router per event loop: its async clients belong to the loop that first used them.
_routers: weakref.WeakKeyDictionary[asyncio.AbstractEventLoop, Any] = weakref.WeakKeyDictionary()
_router_lock = threading.Lock()


def webrouter_importable() -> bool:
    """Return True when the ``web_router`` package can be imported (no network I/O)."""
    try:
        import web_router  # noqa: F401 - availability probe only
    except ImportError:
        return False
    return True


def _get_router() -> Any:
    """One router per running event loop, so cooldowns carry across calls on that loop."""
    loop = asyncio.get_running_loop()
    with _router_lock:
        router = _routers.get(loop)
        if router is None:
            from web_router import AsyncWebRouter

            router = AsyncWebRouter(use_environment=False)
            _routers[loop] = router
        return router


class WebRouterWebSearchProvider(WebSearchProvider):
    """WebRouter search provider (keyless, search only)."""

    @property
    def name(self) -> str:
        return "webrouter"

    @property
    def display_name(self) -> str:
        return "WebRouter"

    def is_available(self) -> bool:
        """Ready only when a backend setting names it and the package is installed.

        Installing the extra alone changes nothing: it must also be chosen.
        """
        return provider_selected("webrouter") and webrouter_importable()

    async def search(self, query: str, limit: int = 5) -> dict[str, Any]:
        """Execute a keyless WebRouter search and return normalized results."""
        if not webrouter_importable():
            return {
                "success": False,
                "error": 'webrouter package is not installed - run `pip install "misaka[webrouter]"`',
            }
        safe_limit = min(max(1, int(limit)), 20)
        try:
            router = _get_router()
            # One deadline for the whole call, fallbacks between backends included.
            async with account_call("web_search", "webrouter", query, unit="provider_operation"):
                response = await router.search(
                    query,
                    max_results=safe_limit,
                    timeout=float(operation_seconds("webrouter")),
                    data_apis=False,
                )
        except Exception as exc:  # noqa: BLE001 - surface as failure, like the other backends
            logger.warning("WebRouter search error: %s", exc)
            return {"success": False, "error": f"WebRouter search failed: {exc}"}

        web_results = []
        for item in response.results:
            url = str(item.url or "").strip()
            if not url.startswith(("http://", "https://")):
                continue
            web_results.append(
                {
                    "url": url,
                    "title": str(item.title or ""),
                    "description": str(item.description or ""),
                    "position": len(web_results) + 1,
                }
            )
        logger.info("WebRouter search '%s': %d results (limit %d)", query, len(web_results), limit)
        return {"success": True, "data": {"web": web_results}}

    def get_setup_schema(self) -> dict[str, Any]:
        return {
            "name": "WebRouter",
            "badge": "free - no key - search only",
            "tag": "Keyless search via the webrouter Python package",
            "env_vars": [],
        }
