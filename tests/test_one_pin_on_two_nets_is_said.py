# SPDX-License-Identifier: Apache-2.0
# Copyright (c) 2026 George Saliba <george.saliba@salitronic.com>
"""Two parts under one designator are not read as one part.

The net reads merge the copies of a multi-part symbol by designator and pin.
Two different resistors both called R1 went the same way: the second one's
nets were dropped, and only repeats_skipped counted them. A pin that copies
name different nets for is now listed under each net and named in conflicts.
"""
from __future__ import annotations

import asyncio
from pathlib import Path

import pytest

from eda_agent.tools import project as project_tools

from tests.pascal_source import load

_PROJECT_PAS = Path(__file__).resolve().parents[1] / "scripts" / "altium" / "Project.pas"


@pytest.fixture(scope="module")
def units():
    return {k: " ".join(v.split()) for k, v in load(_PROJECT_PAS, minimum=10).items()}


def test_get_nets_lists_a_pin_once_per_net_it_is_on(units):
    body = units["Proj_GetNets"]
    first = body.index("If Pass = 1 Then")
    found = body.index("(NetsSeen.IndexOf(Key + '|' + NetName) < 0)", first)
    # Compared before this copy's own net is noted, or nothing ever differs.
    assert found < body.index("Named.Add(Key);", first)
    own_key = body.index("If Torn.IndexOf(Key) >= 0 Then If IsNamedNet(NetName) Then "
                         "Key := Key + '|' + NetName;")
    assert own_key < body.index("If (Listed.IndexOf(Key) >= 0)")
    assert "',\"conflicts\":[' + Conflicts + ']'" in body
    assert '","nets":[' in body and "(Pin.DM_PinNumber <> '')" in body
    assert "NetsSeen.Free;" in body and "Torn.Free;" in body


def test_connectivity_names_both_nets_of_such_a_pin(units):
    body = units["ConnectivityEntries"]
    # Compared before this copy's own net is noted.
    assert (body.index("(Nets.IndexOf(Key + '|' + Net) < 0) And (SeenNetCount(Nets, Key) > 0)")
            < body.index("Nets.Add(Key + '|' + Net);"))
    assert '\'","nets":[\' + SeenNetsJson(Nets, Torn[K])' in body
    assert "',\"conflicts\":[' + Entry + ']'" in body
    assert "Torn.Free;" in body and "Lone.Free;" in body


def test_a_net_of_the_pin_alone_is_no_second_net(units):
    """A dual op-amp with its supply wired on one part read GND and NetU1_4."""
    drop = units["DropLoneAutoNets"]
    # Only a net named after the pin itself, and only when no other pin is on it.
    assert "(Copy(Net, 1, 3) = 'Net')" in drop and "= '_' + PinNum)" in drop
    assert drop.index("If Lone.Count = 0 Then Exit;") < drop.index("GetCompiledDocs(")
    assert "And (Lone[L] <> Entry) Then Lone.Delete(L);" in drop
    assert "If SeenNetCount(Seen, Torn[I]) < 2 Then Torn.Delete(I);" in drop

    nets = units["Proj_GetNets"]
    dropped = nets.index("If Pass = 2 Then DropLoneAutoNets(Project, NetsSeen, Torn, Lone);")
    unnamed = nets.index("If Lone.IndexOf(Key + '|' + NetName) >= 0 Then NetName := '?';")
    assert dropped < unnamed < nets.index("If (Listed.IndexOf(Key) >= 0)")

    body = units["ConnectivityEntries"]
    dropped = body.index("DropLoneAutoNets(Project, Nets, Torn, Lone);")
    assert body.index("Nets.Add(Key + '|' + Net);") < dropped < body.index("Matched.Add(Desig);")
    assert "Or (Lone.IndexOf(Key + '|' + Net) >= 0))" in body[dropped:]


class _Mcp:
    def __init__(self):
        self.tools = {}

    def tool(self, *a, **k):
        def register(fn):
            self.tools[fn.__name__] = fn
            return fn
        return register


def _export(monkeypatch, tmp_path, conflicts):
    class Bridge:
        async def send_command_async(self, command, params=None, timeout=None):
            pins = [{"component": "R1", "pin": "1", "pin_name": "1", "net": n}
                    for n in ("GND", "VIN")]
            return {"pins": pins, "conflicts": conflicts}
    monkeypatch.setattr(project_tools, "get_bridge", lambda: Bridge())
    mcp = _Mcp()
    project_tools.register_project_tools(mcp)
    return asyncio.run(mcp.tools["proj_export_netlist"](output_path=str(tmp_path / "a.net")))


def test_the_netlist_file_says_which_designator_is_shared(monkeypatch, tmp_path):
    out = _export(monkeypatch, tmp_path, [{"component": "R1", "pin": "1", "nets": ["GND", "VIN"]}])
    assert out["conflicts"] == [{"component": "R1", "pin": "1", "nets": ["GND", "VIN"]}]
    assert out["note"].startswith("R1:")


def test_a_netlist_without_one_says_nothing(monkeypatch, tmp_path):
    assert not {"conflicts", "note"} & set(_export(monkeypatch, tmp_path, []))
