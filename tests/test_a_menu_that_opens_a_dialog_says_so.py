# SPDX-License-Identifier: Apache-2.0
# Copyright (c) 2026 George Saliba <george.saliba@salitronic.com>
"""A menu command whose job is a dialog answers when the dialog is up (#527).

Project|Component Links opens Edit Component Links, which holds the
bridge; the call reported a timeout although the dialog was what was
asked for.
"""
from __future__ import annotations

import pytest

from eda_agent.bridge.exceptions import AltiumCommandError, AltiumTimeoutError
from eda_agent.tools import application as app

_TITLE = "Edit Component Links between Schematic Document [A.SchDoc] and PCB Document [A.PcbDoc]"


class _Bridge:
    def __init__(self, first_unmapped: bool):
        self.first_unmapped = first_unmapped

    async def send_command_async(self, command, params=None, timeout=None):
        if command == "application.execute_menu" and self.first_unmapped:
            raise AltiumCommandError(message="unmapped", code="UNMAPPED_MENU_PATH")
        raise AltiumTimeoutError(message="a modal is up",
                                 details={"dialogs": {"dialogs": [{"title": _TITLE}]}})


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
    return captured["app_run_menu"]


@pytest.mark.asyncio
@pytest.mark.parametrize("first_unmapped", [False, True])
async def test_the_expected_dialog_is_the_answer(monkeypatch, first_unmapped):
    run = _tool(monkeypatch, _Bridge(first_unmapped))
    if first_unmapped:
        async def declared(bridge, path, expect_dialog):
            assert expect_dialog == "component links"
            return await bridge.send_command_async("generic.run_process", {})
        monkeypatch.setattr(app, "_run_declared_menu", declared, raising=False)
    out = await run("Project|Component Links", expect_dialog="component links")
    assert out["awaiting_dialog"] is True and out["dialog"] == _TITLE


@pytest.mark.asyncio
async def test_without_expect_dialog_the_timeout_stands(monkeypatch):
    run = _tool(monkeypatch, _Bridge(False))
    with pytest.raises(AltiumTimeoutError):
        await run("Project|Component Links")
    with pytest.raises(AltiumTimeoutError):
        await run("Project|Component Links", expect_dialog="Preferences")
