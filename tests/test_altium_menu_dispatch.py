# SPDX-License-Identifier: Apache-2.0
# Copyright (c) 2026 George Saliba <george.saliba@salitronic.com>
# Copyright (c) 2026 eda-agent contributors
"""Menu lookup fallbacks, dispatch results, and modal ownership."""

from types import SimpleNamespace

import pytest

from eda_agent.bridge.exceptions import AltiumCommandError, AltiumTimeoutError
from eda_agent.tools import application
from eda_agent.tools.registry import ToolRegistry
from eda_agent.ui import altium_menus


PATH = "Project|Component Links"
TITLE = "Edit Component Links between Schematic Document and PCB Document"


@pytest.fixture
def bridge(monkeypatch):
    class Stub:
        calls = []
        first = {"mapped": False, "menu_path": PATH}
        process = {"dispatched": True}

        async def send_command_async(self, command, arguments):
            self.calls.append((command, arguments))
            if command == "application.get_active_document":
                return {"document_kind": "PCB", "file_path": "Test.PcbDoc"}
            response = self.first if command == "application.execute_menu" else self.process
            if isinstance(response, Exception):
                raise response
            return response

    stub = Stub()
    monkeypatch.setattr(application, "get_bridge", lambda: stub)
    monkeypatch.setattr(altium_menus, "resolve", lambda *_: SimpleNamespace(
        path=PATH.split("|"), command="WorkspaceManager:DocumentOptions",
        params="ObjectKind = Project | Action = ComponentLinking", shortcut=""))
    return stub


async def run_menu(path=PATH, expect_dialog=""):
    registry = ToolRegistry()
    application.register_application_tools(registry)
    tool = next(tool for tool in await registry.list_tools() if tool.name == "app_run_menu")
    return await tool.fn(path, expect_dialog=expect_dialog)


@pytest.mark.asyncio
@pytest.mark.parametrize("miss", [
    {"mapped": False, "menu_path": PATH},
    AltiumCommandError("unmapped", code="UNMAPPED_MENU_PATH"),
])
async def test_each_script_version_resolves_and_dispatches_once(bridge, miss):
    bridge.first = miss
    result = await run_menu()
    assert result["dispatched"] and not result["outcome_verified"]
    assert bridge.calls == [
        ("application.execute_menu", {"menu_path": PATH, "unmapped_ok": True}),
        ("application.get_active_document", {}),
        ("generic.run_process", {
            "process": "WorkspaceManager:DocumentOptions",
            "params": "ObjectKind=Project|Action=ComponentLinking",
            "target_document": "Test.PcbDoc",
        }),
    ]


@pytest.mark.asyncio
async def test_missing_native_menu_returns_only_the_final_error(bridge, monkeypatch):
    monkeypatch.setattr(altium_menus, "resolve", lambda *_: None)
    monkeypatch.setattr(altium_menus, "nearest", lambda *_: [PATH])
    result = await run_menu("Project|Unknown")
    assert result["error"] == "UNMAPPED_MENU_PATH" and not result["dispatched"]
    assert result["nearest"] == [PATH]
    assert len(bridge.calls) == 2


@pytest.mark.asyncio
async def test_dedicated_tool_refusal_never_enters_native_lookup(bridge):
    bridge.first = AltiumCommandError("use the DRC tool", code="USE_DEDICATED_TOOL")
    with pytest.raises(AltiumCommandError, match="use the DRC tool"):
        await run_menu("Tools|Design Rule Check")
    assert len(bridge.calls) == 1


@pytest.mark.asyncio
@pytest.mark.parametrize(("owned", "title", "pending"), [
    (True, TITLE, True),
    (False, TITLE, False),
    (True, "Unexpected error", False),
    (False, "", False),
])
async def test_only_the_requests_component_links_dialog_is_pending(
        bridge, owned, title, pending):
    bridge.process = AltiumTimeoutError("bridge stopped waiting", details={
        "dialog_for_request": owned,
        "dialogs": {"blocked": bool(title), "dialogs": [{"title": title}] if title else []},
    })
    if not pending:
        with pytest.raises(AltiumTimeoutError):
            await run_menu()
        return
    result = await run_menu()
    assert result["status"] == "awaiting_dialog"
    assert result["dialog_title"] == TITLE
    assert result["next_tool"] == "app_list_open_dialogs"
    assert not result["outcome_verified"]
    assert result["awaiting_dialog"] and result["dialog"] == TITLE


@pytest.mark.asyncio
@pytest.mark.parametrize("owned,expected", [
    (True, "component links"), (False, "component links"), (True, "Preferences"),
])
async def test_explicit_dialog_requires_matching_title_and_ownership(bridge, owned, expected):
    bridge.first = {"mapped": False, "menu_path": PATH}
    bridge.process = AltiumTimeoutError("waiting", details={
        "dialog_for_request": owned,
        "dialogs": {"blocked": True, "dialogs": [{"title": TITLE}]},
    })
    if not owned or expected == "Preferences":
        with pytest.raises(AltiumTimeoutError):
            await run_menu(expect_dialog=expected)
        return
    result = await run_menu(expect_dialog=expected)
    assert result["awaiting_dialog"] and result["status"] == "awaiting_dialog"
    assert result["dialog"] == result["dialog_title"] == TITLE
    assert result["outcome_verified"] and len(bridge.calls) == 3
