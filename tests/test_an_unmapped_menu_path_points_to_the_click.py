# SPDX-License-Identifier: Apache-2.0
# Copyright (c) 2026 George Saliba <george.saliba@salitronic.com>
"""A menu path Altium's menu files do not hold points to the click.

"Project|Validate PCB Project <name>.PrjPcb" was refused by the menu run
with UNMAPPED_MENU_PATH and an empty ``nearest``, while the click mode
listed that item first and ran it: Altium builds the item while it runs,
so no menu file declares it. The refusal now says where such an item is
reached.
"""
from __future__ import annotations

import asyncio

from eda_agent.tools import application as app
from eda_agent.ui import altium_menus


class _Bridge:
    def __init__(self):
        self.sent = []

    async def send_command_async(self, command, params, **kwargs):
        self.sent.append(command)
        return {"document_kind": "SCH"}


def test_the_refusal_names_the_tool_that_clicks_the_real_menu(monkeypatch):
    monkeypatch.setattr(altium_menus, "resolve", lambda path, editor: None)
    monkeypatch.setattr(altium_menus, "nearest", lambda path, editor, n: [])
    bridge = _Bridge()
    reply = asyncio.run(app._run_declared_menu(
        bridge, "Project|Validate PCB Project Board.PrjPcb"))
    assert reply["error"] == "UNMAPPED_MENU_PATH" and reply["dispatched"] is False
    assert reply["nearest"] == []
    assert "app_click_menu" in reply["next_step"] and "list_only" in reply["next_step"]
    # The full surface lists app_menu; app_click_menu is its click mode.
    assert 'app_menu with how="click"' in reply["next_step"]
    assert bridge.sent == ["application.get_active_document"]
