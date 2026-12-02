# SPDX-License-Identifier: Apache-2.0
# Copyright (c) 2026 George Saliba <george.saliba@salitronic.com>
"""app_context reads the document in front without moving the focus.

It asked for the active document the way any command does, with this
session's document attached, so Altium first put that document back in
front: a person working on another sheet had their tab taken away by a
call that only reads, and the reply named the session's document as the
active one. It now asks for the front as it is and names the session's
document beside it.
"""
from __future__ import annotations

import asyncio

from eda_agent.tools import application as app_mod
from eda_agent.tools.registry import ToolRegistry


def _tools():
    registry = ToolRegistry()
    app_mod.register_application_tools(registry)
    return {t.name: t.fn for t in asyncio.run(registry.list_tools())}


class _Bridge:
    session_document = r"C:\p\A.SchDoc"

    def __init__(self):
        self.sent = []

    def is_altium_running(self):
        return True

    def ping_with_version(self):
        return {"pong": True, "script_version": "test", "altium_version": "26.0"}

    async def send_command_async(self, command, params=None, *args, **kwargs):
        self.sent.append((command, dict(params or {})))
        if command == "application.get_active_document":
            front = (params or {}).get("front") == "true"
            return {"file_path": r"C:\p\B.SchDoc" if front else self.session_document}
        if command == "application.get_open_documents":
            return []
        return {}


def _run(monkeypatch):
    bridge = _Bridge()
    monkeypatch.setattr(app_mod, "get_bridge", lambda: bridge)
    monkeypatch.setattr(app_mod, "_bundled_script_version", lambda: "test")
    return asyncio.run(_tools()["app_context"]()), bridge


def test_the_front_is_read_as_it_is(monkeypatch):
    out, bridge = _run(monkeypatch)
    asks = [p for c, p in bridge.sent if c == "application.get_active_document"]
    assert asks == [{"front": "true"}]
    assert out["active_document"]["file_path"] == r"C:\p\B.SchDoc"


def test_the_sessions_document_is_named_beside_it(monkeypatch):
    out, _ = _run(monkeypatch)
    assert out["session_document"] == r"C:\p\A.SchDoc"
    assert any(r"C:\p\A.SchDoc" in w and r"C:\p\B.SchDoc" in w
               for w in out["warnings"])


def test_the_bridge_names_its_session_document(tmp_path):
    from eda_agent.bridge import altium_bridge as ab
    assert isinstance(ab.AltiumBridge.session_document, property)
