# SPDX-License-Identifier: Apache-2.0
# Copyright (c) 2026 George Saliba <george.saliba@salitronic.com>
"""pcb_get_clearance_violations(net=...) looks at the nets of the objects.

The filter matched the net against the violation's description and name
only. A violation whose text does not name its net was left out, and the
reply said ``violation_count: 0`` for a net with stored violations.
"""

from __future__ import annotations

import asyncio

import pytest

from eda_agent.tools import pcb


def _violation(net1, net2="", description=""):
    return {"name": "Clearance Constraint", "description": description,
            "primitive1": {"net": net1}, "primitive2": {"net": net2}}


class _Board:
    """Answers as the Pascal handler does: the filter is on the text."""

    def __init__(self, stored):
        self.stored = stored
        self.sent = []

    async def send_command_async(self, command, params, timeout=None):
        assert command == "pcb.get_clearance_violations"
        self.sent.append(params)
        text = params.get("net", "")
        offset, limit = params.get("offset", 0), params.get("limit", 200)
        match = [v for v in self.stored if text in v["description"] or text in v["name"]]
        rows = match[offset:offset + limit]
        return {"violation_count": len(match), "offset": offset, "limit": limit,
                "returned": len(rows), "has_more": offset + len(rows) < len(match),
                "drc_triggered": False, "note": "no DRC was run", "violations": rows}


@pytest.fixture
def ask(monkeypatch):
    captured = {}

    class _Mcp:
        def tool(self, *a, **k):
            def deco(fn):
                captured[fn.__name__] = fn
                return fn
            return deco

        def __getattr__(self, name):
            return lambda *a, **k: (lambda fn: fn)

    pcb.register_pcb_tools(_Mcp())

    def run(stored, **kwargs):
        board = _Board(stored)
        monkeypatch.setattr(pcb, "get_bridge", lambda: board)
        return asyncio.run(captured["pcb_get_clearance_violations"](**kwargs)), board
    return run


def test_a_violation_whose_text_does_not_name_the_net_is_found(ask):
    stored = [_violation("CLK"), _violation("GND", "clk"), _violation("GND", "DATA")]
    got, _ = ask(stored, net="CLK")
    assert got["violation_count"] == got["returned"] == 2
    assert got["violations"] == stored[:2]
    assert got["violations_stored"] == 3


def test_a_net_is_matched_by_its_whole_name(ask):
    got, _ = ask([_violation("D10"), _violation("GND", "D1")], net="D1")
    assert [v["primitive2"]["net"] for v in got["violations"]] == ["D1"]


def test_the_text_still_matches(ask):
    got, _ = ask([_violation("", description="Un-Routed Net Constraint: Net CLK")], net="CLK")
    assert got["violation_count"] == 1


def test_a_clean_net_on_a_board_with_violations_says_how_many_are_stored(ask):
    got, _ = ask([_violation("GND")], net="CLK")
    assert (got["violation_count"], got["violations_stored"]) == (0, 1)
    assert got["violations"] == [] and got["has_more"] is False


def test_the_matches_are_paged_over_every_stored_violation(ask, monkeypatch):
    monkeypatch.setattr(pcb, "_VIOLATION_PAGE", 200)
    stored = [_violation("CLK" if i % 2 else "GND", str(i)) for i in range(450)]
    got, board = ask(stored, net="CLK", offset=220, limit=3)
    assert [p.get("offset", 0) for p in board.sent] == [0, 200, 400]
    assert got["violation_count"] == 225 and got["returned"] == 3
    assert got["violations"] == stored[441:447:2] and got["has_more"] is True
    got, _ = ask(stored, net="CLK", offset=224)
    assert got["returned"] == 1 and got["has_more"] is False


def test_without_a_net_one_request_is_sent_as_before(ask):
    got, board = ask([_violation("CLK")], offset=1, limit=5)
    assert board.sent == [{"offset": 1, "limit": 5}]
    assert "violations_stored" not in got
