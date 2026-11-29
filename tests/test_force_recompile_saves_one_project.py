# SPDX-License-Identifier: Apache-2.0
# Copyright (c) 2026 George Saliba <george.saliba@salitronic.com>
"""A forced compile saves only its own project's edited sheets.

force_recompile (on the net and connectivity reads) and proj_force_recompile
save the target project's schematic sheets and harness files that are
modified or were edited, then compile. They never write another project, a
free document, the project's board or libraries, or its project file, and
they do not open any file to decide what to save.
"""
from __future__ import annotations

import asyncio
import re
from pathlib import Path

from eda_agent.tools import project

_SCRIPTS = Path(__file__).resolve().parents[1] / "scripts" / "altium"


def _text(unit: str) -> str:
    return (_SCRIPTS / unit).read_text(encoding="utf-8", errors="replace")


def _routine(unit: str, head: str) -> str:
    text = _text(unit)
    start = text.index(head)
    body = text[start:text.index("\nEnd;", start)]
    # Whole comment lines out, so a word in a comment cannot pass a check.
    return re.sub(r"(?m)^\s*\{[^}]*\}\s*$", "", body)


def test_the_sheet_pass_walks_one_project_and_saves_only_sheets():
    body = _routine("Main.pas", "Procedure SaveProjectSheets(Project : IProject);")
    assert "Project.DM_LogicalDocuments(J)" in body
    assert "(Ext = '.SCHDOC') Or (Ext = '.HARNESS')" in body
    assert "SaveOneDocByDocRef(Doc)" in body
    # Only what the editor marks modified or a tool edited is written.
    assert "SaveScope := 'edited'" in body and "SaveScope := Scope" in body
    for other in ("SaveAllDirty", "SaveProjectMembers", "SaveProjectFile",
                  "DM_Projects", "DM_FreeDocumentsProject", "LoadTextFile"):
        assert other not in body, other


def test_both_forced_compiles_use_the_sheet_pass():
    for head in ("Procedure ForceRecompileIfRequested(",
                 "Function Proj_ForceRecompile("):
        body = _routine("Project.pas", head)
        assert "SaveProjectSheets(Project)" in body, head
        assert "SaveAllDirty" not in body, head
        assert "LoadTextFile" not in body, head


def test_the_sheet_pass_is_built_before_its_callers():
    order = re.findall(r"'(\w+\.pas)'", (_SCRIPTS / "build.py").read_text())
    assert order.index("Main.pas") < order.index("Project.pas")


def test_proj_force_recompile_takes_a_project_and_reports_what_it_saved():
    body = _routine("Project.pas", "Function Proj_ForceRecompile(")
    assert "ExtractJsonValue(Params, 'project_path')" in body
    assert "FindProjectByPath(Workspace, ProjectPath)" in body
    assert "'\"sheets_saved\":' + IntToStr(Saved)" in body


class _Bridge:
    def __init__(self):
        self.sent = []

    async def send_command_async(self, command, params=None, timeout=None):
        self.sent.append((command, dict(params or {})))
        return {"recompiled": True, "sheets_saved": 1}


def _tool(monkeypatch):
    bridge = _Bridge()
    monkeypatch.setattr(project, "get_bridge", lambda: bridge)
    tools = {}

    class _Mcp:
        def tool(self, *a, **k):
            def deco(fn):
                tools[fn.__name__] = fn
                return fn
            return deco

        def __getattr__(self, name):
            return lambda *a, **k: (lambda fn: fn)

    project.register_project_tools(_Mcp())
    return tools["proj_force_recompile"], bridge


def test_the_tool_sends_the_project_only_when_given(monkeypatch):
    tool, bridge = _tool(monkeypatch)
    asyncio.run(tool(project_path=r"C:\p\A.PrjPcb"))
    asyncio.run(tool())
    assert bridge.sent == [
        ("project.force_recompile", {"project_path": r"C:\p\A.PrjPcb"}),
        ("project.force_recompile", {}),
    ]
