# SPDX-License-Identifier: Apache-2.0
# Copyright (c) 2026 George Saliba <george.saliba@salitronic.com>
"""Batch DRC refuses shelved polygons before Altium can pop a modal dialog.

Measured on AD 26.11: Board.RunBatchDesignRuleCheck raises a blocking modal
('Design Rule Check' / 'Design contains shelved or modified (but not repoured)
polygons.') whenever any polygon has Poly.Poured = False, freezing the
single-threaded DelphiScript polling loop across all sessions. Checking first
returns SHELVED_POLYGONS immediately, and pcb_repour_polygons(restore_shelved=True)
restores shelved polygons through PCB:ShelvePolygons before repouring.
"""
from __future__ import annotations

import asyncio
from pathlib import Path

from eda_agent.tools import pcb as pcb_tools
from tests.pascal_source import load, strip_comments

_PCB = Path(__file__).resolve().parents[1] / "scripts" / "altium" / "PCB.pas"


def test_batch_drc_checks_for_shelved_polygons_before_running():
    fns = load(_PCB)
    helper = strip_comments(fns["DrcShelvedPolygons"])
    assert "MkSet(ePolyObject)" in helper
    assert "If Not Poly.Poured Then" in helper
    assert "Board.BoardIterator_Destroy(Iter);" in helper

    drc = strip_comments(fns["PCB_RunDRC"])
    guard = drc.index("ShelvedPolys := DrcShelvedPolygons(Board);")
    refuse = drc.index("'SHELVED_POLYGONS'")
    batch = drc.index("Board.RunBatchDesignRuleCheck(ReportPath, 0, False, False)")
    assert guard < refuse < batch


def test_batch_drc_checks_for_changed_pours_before_running():
    """Poured stays True on a pour that only needs a repour (AD 23.3.1)."""
    fns = load(_PCB)
    helper = strip_comments(fns["DrcModifiedPolygons"])
    assert "MkSet(ePolyObject)" in helper
    assert "If Poly.Poured And Poly.GetState_CopperPourInvalid Then" in helper
    assert "Board.BoardIterator_Destroy(Iter);" in helper

    drc = strip_comments(fns["PCB_RunDRC"])
    guard = drc.index("ModifiedPolys := DrcModifiedPolygons(Board);")
    refuse = drc.index("'MODIFIED_POLYGONS'")
    batch = drc.index("Board.RunBatchDesignRuleCheck(ReportPath, 0, False, False)")
    assert guard < refuse < batch


def test_repour_polygons_restores_shelved_when_requested(monkeypatch):
    fns = load(_PCB)
    helper = strip_comments(fns["RestoreShelvedPolygons"])
    assert "RunProcess('PCB:ShelvePolygons');" in helper
    assert "If Not Poly.Poured Then" in helper

    repour = strip_comments(fns["PCB_RepourPolygons"])
    assert "ExtractJsonValue(Params, 'restore_shelved')" in repour
    assert "RestoredCount := RestoreShelvedPolygons(Board);" in repour
    assert ',"restored_shelved":' in repour
    assert "RunProcess(" not in repour

    sent = []

    class _Bridge:
        async def send_command_async(self, command, params=None, timeout=None):
            sent.append((command, dict(params or {})))
            return {"repoured": True, "rebuilt": 2, "restored_shelved": 2, "items": []}

    class _Mcp:
        def __init__(self):
            self.tools = {}

        def tool(self, *args, **kwargs):
            def register(fn):
                self.tools[fn.__name__] = fn
                return fn
            return register

    monkeypatch.setattr(pcb_tools, "get_bridge", lambda: _Bridge())
    mcp = _Mcp()
    pcb_tools.register_pcb_tools(mcp)

    asyncio.run(mcp.tools["pcb_repour_polygons"]())
    asyncio.run(mcp.tools["pcb_repour_polygons"](restore_shelved=True))
    assert sent == [
        ("pcb.repour_polygons", {}),
        ("pcb.repour_polygons", {"restore_shelved": "true"}),
    ]
