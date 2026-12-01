# SPDX-License-Identifier: Apache-2.0
# Copyright (c) 2026 George Saliba <george.saliba@salitronic.com>
"""pcb_tidy_tracks marks pad/via-landed short stubs so SHORT_TRACKS passes.

Measured live: pcb_tidy_tracks ran gloss(board) and sent the generated create
list to pcb_apply_geometry_map, which checks staircase.short(new_tracks) with
empty pads and vias. Legitimate pad-exit stubs shorter than their track width
were rejected with SHORT_TRACKS. Marking landed stubs via
staircase.landed_stubs lets pad/via stubs pass while floating blobs are still
refused.
"""
from __future__ import annotations

import asyncio
import json
from pathlib import Path
from types import SimpleNamespace

from eda_agent.layout import staircase
from eda_agent.tools import pcb as pcb_tools


class _Mcp:
    def __init__(self):
        self.tools = {}

    def tool(self, *args, **kwargs):
        def register(fn):
            self.tools[fn.__name__] = fn
            return fn
        return register


def test_tidy_tracks_marks_landed_short_stubs_and_still_refuses_floating_blobs(
    monkeypatch, tmp_path
):
    pad = SimpleNamespace(
        x=100.0, y=200.0,
        copper=[SimpleNamespace(layer="TopLayer", offset_x=0.0, offset_y=0.0, w=20.0, h=20.0)],
    )
    via = SimpleNamespace(x=500.0, y=500.0, diameter=30.0)
    t_pad_stub = SimpleNamespace(
        x1=100.0, y1=200.0, x2=112.0, y2=200.0, width=30.0, layer="TopLayer", net="VIN_FUSED"
    )
    t_via_stub = SimpleNamespace(
        x1=500.0, y1=500.0, x2=505.0, y2=505.0, width=10.0, layer="BottomLayer", net="ETH_RX_P"
    )
    t_floating = SimpleNamespace(
        x1=800.0, y1=800.0, x2=805.0, y2=800.0, width=10.0, layer="TopLayer", net="BAD_NET"
    )
    t_long = SimpleNamespace(
        x1=112.0, y1=200.0, x2=250.0, y2=200.0, width=30.0, layer="TopLayer", net="VIN_FUSED"
    )

    assert staircase.landed_stubs(
        [t_pad_stub, t_via_stub, t_floating, t_long], [pad], [via]
    ) == {0, 1}

    class _Board:
        def __init__(self, tracks):
            self.tracks = list(tracks)
            self.pads = [pad]
            self.vias = [via]

    class _Report:
        def as_dict(self):
            return {"runs": 1, "relaid": 1, "nets": ["VIN_FUSED"]}

    old_t = SimpleNamespace(
        x1=100.0, y1=200.0, x2=250.0, y2=200.0, width=30.0, layer="TopLayer", net="VIN_FUSED"
    )

    def _fake_gloss_ok(board, *args, **kwargs):
        board.tracks[:] = [t_pad_stub, t_long]
        return _Report()

    def _fake_gloss_floating(board, *args, **kwargs):
        board.tracks[:] = [t_floating]
        return _Report()

    sent = []

    class _Bridge:
        config = SimpleNamespace(workspace_dir=tmp_path)

        async def send_command_async(self, command, params=None, timeout=None):
            sent.append(command)
            if command == "pcb.dump_free_primitives":
                Path(params["out_path"]).write_text("", encoding="utf-8")
                return {"written": 0}
            return {"success": True}

    from eda_agent import config as cfg_mod
    from eda_agent.layout import read_altium
    from eda_agent.layout.route import brief as brief_mod
    from eda_agent.layout.route import gloss as gloss_mod

    monkeypatch.setattr(pcb_tools, "get_bridge", lambda: _Bridge())
    monkeypatch.setattr(cfg_mod, "get_config", lambda: SimpleNamespace(workspace_dir=tmp_path))
    monkeypatch.setattr(read_altium, "read_live_board", lambda bp: _Board([old_t]))
    monkeypatch.setattr(
        brief_mod, "load",
        lambda bp: SimpleNamespace(of={}, spacing_pairs=lambda b: {}, barrier_sides=lambda b: {}, areas=[]),
    )

    mcp = _Mcp()
    pcb_tools.register_pcb_tools(mcp)

    monkeypatch.setattr(gloss_mod, "gloss", _fake_gloss_ok)
    ok_res = asyncio.run(mcp.tools["pcb_tidy_tracks"](board_path=r"C:\b\b.PcbDoc", dry_run=True))
    saved_map = json.loads((tmp_path / "tidy_tracks_map.json").read_text(encoding="utf-8"))
    assert saved_map["create"][0].get("stub") is True
    assert "stub" not in saved_map["create"][1]
    assert ok_res["map"].get("error") != "SHORT_TRACKS"
    assert "pcb.dump_free_primitives" in sent

    sent.clear()
    monkeypatch.setattr(gloss_mod, "gloss", _fake_gloss_floating)
    bad_res = asyncio.run(mcp.tools["pcb_tidy_tracks"](board_path=r"C:\b\b.PcbDoc", dry_run=True))
    assert bad_res["map"]["error"] == "SHORT_TRACKS"
    assert sent == []
