"""An offline session must not start a vocabulary download in a background thread."""
import sys
from types import SimpleNamespace

from misaka.extensions.misaka_lcm.vendor import tokens


def test_offline_estimator_skips_network_backed_encoder(monkeypatch):
    requested = []
    monkeypatch.setitem(sys.modules, "tiktoken", SimpleNamespace(get_encoding=requested.append))
    monkeypatch.setenv("MISAKA_OFFLINE", "1")
    assert tokens._load_encoder() is None
    assert requested == []
    monkeypatch.delenv("MISAKA_OFFLINE")
    tokens._load_encoder()
    assert requested == ["cl100k_base"]
