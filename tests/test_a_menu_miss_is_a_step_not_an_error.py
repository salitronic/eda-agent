# SPDX-License-Identifier: Apache-2.0
# Copyright (c) 2026 George Saliba <george.saliba@salitronic.com>
"""A path the bridge does not map is a step for app_run_menu, not an error (#535).

app_run_menu asks the bridge's own short list first and the installed
menus next. A miss in the first list came back as UNMAPPED_MENU_PATH, so
the in-Altium log and the server's log both showed a failed command
before the installed menu ran it. Measured on AD 26.12.2.8 with View|Fit
Board: activity.log held ``application.execute_menu ... "success":false``
and the call then zoomed the board.

The tool now asks with ``unmapped_ok`` and the bridge answers a miss with
``mapped: false``. An older script that still raises the error is handled
as before.
"""
from __future__ import annotations

import re
from pathlib import Path

import pytest

from eda_agent.bridge.exceptions import AltiumCommandError
from eda_agent.tools import application as app

_ALT = Path(__file__).resolve().parents[1] / "scripts" / "altium"


class _Bridge:
    def __init__(self, old_script: bool):
        self.old_script = old_script
        self.sent = []

    async def send_command_async(self, command, params=None, timeout=None):
        self.sent.append((command, dict(params or {})))
        if command == "application.execute_menu":
            if self.old_script:
                raise AltiumCommandError(message="unmapped", code="UNMAPPED_MENU_PATH")
            assert params.get("unmapped_ok") is True
            return {"mapped": False, "menu_path": params["menu_path"]}
        raise AssertionError(command)


def _tool(monkeypatch, bridge):
    monkeypatch.setattr(app, "get_bridge", lambda: bridge)
    captured = {}

    class DummyMcp:
        def tool(self, *a, **k):
            def deco(fn):
                captured[fn.__name__] = fn
                return fn
            return deco

    app.register_application_tools(DummyMcp())

    async def declared(b, path, expect_dialog):
        assert expect_dialog == ""
        return {"success": True, "menu_path": path, "command": "PCB:Zoom"}
    monkeypatch.setattr(app, "_run_declared_menu", declared)
    return captured["app_run_menu"]


@pytest.mark.asyncio
@pytest.mark.parametrize("old_script", [False, True])
async def test_a_miss_goes_on_to_the_installed_menu(monkeypatch, old_script):
    bridge = _Bridge(old_script)
    run = _tool(monkeypatch, bridge)
    out = await run("View|Fit Board")
    assert out == {"success": True, "menu_path": "View|Fit Board", "command": "PCB:Zoom"}
    assert bridge.sent[0] == ("application.execute_menu",
                              {"menu_path": "View|Fit Board", "unmapped_ok": True})


def _handler() -> str:
    text = (_ALT / "Application.pas").read_text(encoding="utf-8")
    start = text.index("Function App_ExecuteMenu(")
    return text[start:text.index("\nEnd;", start)]


def test_the_bridge_answers_a_miss_only_when_asked():
    body = _handler()
    asked = body.index("ExtractJsonValue(Params, 'unmapped_ok') = 'true'")
    answer = body.index('{"mapped":false', asked)
    refusal = body.index("BuildErrorResponse(RequestId, 'UNMAPPED_MENU_PATH'")
    # The answer is given inside the asked branch, which exits before the
    # refusal every other caller still gets.
    assert asked < answer < refusal
    assert re.search(r"mapped\":false.*?Exit;", body[answer:refusal], re.S)
