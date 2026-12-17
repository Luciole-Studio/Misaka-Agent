"""The optional keyless WebRouter backend. A stand-in ``web_router`` module replaces the
package, so nothing here touches the network."""

from __future__ import annotations

import asyncio
import sys
import types
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from webconf import write_web

from misaka.core.web import registry
from misaka.core.web.backends import webrouter


@pytest.fixture(autouse=True)
def web_home():
    registry.reset_for_tests()
    yield
    registry.reset_for_tests()


@pytest.fixture
def fake_web_router(monkeypatch):
    created = []

    class FakeAsyncWebRouter:
        def __init__(self, **kwargs):
            self.kwargs = kwargs
            self.loop = None
            created.append(self)
            self.search = AsyncMock(side_effect=self._bound_to_first_loop)
            self._result = AsyncMock(
                return_value=SimpleNamespace(
                    results=[
                        SimpleNamespace(title="A", url="https://a.example", description="first"),
                        SimpleNamespace(title="no url", url="", description="dropped"),
                        SimpleNamespace(title="B", url="https://b.example", description=""),
                        SimpleNamespace(title="rel", url="/go/v1/x", description="relative"),
                    ]
                )
            )

        async def _bound_to_first_loop(self, *args, **kwargs):
            loop = asyncio.get_running_loop()
            self.loop = self.loop or loop
            if self.loop is not loop:
                raise RuntimeError("async clients belong to the event loop that first used them")
            return await self._result(*args, **kwargs)

    module = types.ModuleType("web_router")
    module.AsyncWebRouter = FakeAsyncWebRouter
    monkeypatch.setitem(sys.modules, "web_router", module)
    monkeypatch.setattr(webrouter, "_routers", webrouter.weakref.WeakKeyDictionary())
    return created


async def test_search_is_keyless_shares_one_router_and_normalizes(fake_web_router, monkeypatch):
    monkeypatch.setattr(webrouter, "operation_seconds", lambda _name: 12.0)
    provider = webrouter.WebRouterWebSearchProvider()

    first = await provider.search("misaka", limit=3)
    await provider.search("again", limit=50)

    assert [r.kwargs for r in fake_web_router] == [{"use_environment": False}]
    calls = fake_web_router[0]._result.await_args_list
    assert calls[0].args == ("misaka",)
    assert calls[0].kwargs == {"max_results": 3, "timeout": 12.0, "data_apis": False}
    assert calls[1].kwargs["max_results"] == 20
    assert first == {
        "success": True,
        "data": {
            "web": [
                {"url": "https://a.example", "title": "A", "description": "first", "position": 1},
                {"url": "https://b.example", "title": "B", "description": "", "position": 2},
            ]
        },
    }


def test_each_event_loop_gets_its_own_router(fake_web_router):
    provider = webrouter.WebRouterWebSearchProvider()
    loops = [asyncio.new_event_loop() for _ in range(2)]
    try:
        for loop in loops + loops:
            assert loop.run_until_complete(provider.search("loop"))["success"] is True
    finally:
        for loop in loops:
            loop.close()
    assert len(fake_web_router) == 2


async def test_router_errors_become_a_failed_search(fake_web_router):
    provider = webrouter.WebRouterWebSearchProvider()
    await provider.search("warm up")
    fake_web_router[0]._result.side_effect = RuntimeError("every backend failed")

    result = await provider.search("q")

    assert result == {"success": False, "error": "WebRouter search failed: every backend failed"}


async def test_without_the_package_it_says_how_to_install_it(monkeypatch):
    monkeypatch.setitem(sys.modules, "web_router", None)

    assert registry.is_backend_available("webrouter") is False
    result = await webrouter.WebRouterWebSearchProvider().search("q")

    assert result == {
        "success": False,
        "error": 'webrouter package is not installed - run `pip install "misaka[webrouter]"`',
    }


def test_installed_but_unchosen_it_is_never_picked(fake_web_router):
    registry.ensure_backends_registered()

    assert registry.is_backend_available("webrouter") is False
    assert registry.backend_name() != "webrouter"
    assert registry.search_backend_name() != "webrouter"


def test_choosing_it_selects_it_for_search(fake_web_router):
    write_web({"search_backend": "webrouter"})
    registry.ensure_backends_registered()

    assert registry.is_backend_available("webrouter") is True
    assert registry.search_backend_name() == "webrouter"
