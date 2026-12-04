# SPDX-License-Identifier: Apache-2.0
# Copyright (c) 2026 George Saliba <george.saliba@salitronic.com>
"""Multi-board designs: the connections between boards, their checks, the
assembly export and closing a multi-board project.

The multi-board schematic's connectors and nets come from Altium's compiled
model (Project.pas Proj_MultiboardConnections); each board's own nets from
that board project. The fixture below has the shape measured on Altium's
Mini PC example (AD 26.12): two memory modules built from one board project,
so two connectors share the designator X1 and only the module part of their
unique id tells them apart.
"""
from __future__ import annotations

import asyncio
import re
from pathlib import Path

import pytest

from eda_agent import multiboard as mb
from eda_agent.tools import multiboard as tools_mb
from tests.test_handlers_verify_their_outcome import _body, _decommented, _src

DOC = "d0"
MAIN, WIFI, MEM = r"C:\x\Main.PrjPcb", r"C:\x\WiFi.PrjPcb", r"C:\x\Mem.PrjPcb"


def _uid(module: str, comp: str) -> str:
    return f"{DOC}\\{module}\\{comp}"


def _raw(nets: list[tuple[str, list[tuple[str, str, str]]]]) -> dict:
    comps = [("J13", "292443-1", "M"), ("J8", "AS0A823", "M"), ("P1", "PCIe", "W"),
             ("X1", "SODIMM", "S1"), ("X1", "SODIMM", "S2")]
    return {
        "project": r"C:\x\Sys.PrjMbd", "kind": "Multi-board Design Project",
        "documents": [r"C:\x\Sys.MbsDoc"], "boards": [MAIN, WIFI, MEM],
        "components": [{"designator": d, "comment": c, "unique_id": _uid(m, d + m),
                        "pin_count": 4, "parameters": {"PhysicalPath": "p"}}
                       for d, c, m in comps],
        "nets": [{"name": name, "pins": [[d, pin, pin, _uid(m, d + m)] for d, pin, m in pins]}
                 for name, pins in nets],
    }


def _connectivity(parts: dict[str, tuple[str, dict[str, str]]]) -> dict:
    return {"components": [
        {"designator": d, "comment": c,
         "pins": [{"pin_number": p, "pin_name": p, "net": n} for p, n in nets.items()]}
        for d, (c, nets) in parts.items()]}


BOARDS = {
    MAIN: _connectivity({"J13": ("292443-1", {"1": "SIG", "2": "3V3", "3": "NetJ13_3"}),
                         "J8": ("AS0A823", {"1": "VDD_DDR", "2": "IO_2V5", "3": "IO_2V5"}),
                         "X1": ("Crystal 33MHz", {"1": "NetC1_2"})}),
    WIFI: _connectivity({"P1": ("PCIe", {"1": "SIG", "2": "3V3", "3": "NetP1_3"})}),
    MEM: _connectivity({"X1": ("SODIMM", {"1": "VDD", "2": "VPP", "3": "VDDSPD"})}),
}

GOOD = [("3V3", [("J13", "2", "M"), ("P1", "2", "W")]),
        ("", [("J13", "1", "M"), ("P1", "1", "W")]),
        ("", [("J13", "3", "M"), ("P1", "3", "W")]),
        ("VDD_DDR/VDD", [("J8", "1", "M"), ("X1", "1", "S1")]),
        ("", [("J8", "2", "M"), ("X1", "2", "S1")]),
        ("", [("J8", "3", "M"), ("X1", "3", "S1")])]


def _run(raw, boards=None):
    replies = [(b, (boards or BOARDS).get(b)) for b in raw["boards"]]
    parts = mb.board_parts_from(replies)
    mods = mb.match_boards(mb.modules(raw["components"]), parts)
    conns = mb.connections(raw, mods, parts)
    return mods, conns, mb.audit(raw, mods, conns, limit=10)


# --- matching -------------------------------------------------------------------

def test_the_module_is_the_middle_of_the_unique_id():
    assert mb.module_of(r"b4d0\5854\5859") == "5854"
    assert mb.module_of("5859") == ""


def test_a_module_is_matched_by_designator_and_part_number():
    mods, _, _ = _run(_raw(GOOD))
    assert mods["M"]["board"] == MAIN
    assert mods["W"]["board"] == WIFI
    # X1 is a crystal on the main board: the part number tells them apart
    assert mods["S1"]["board"] == MEM and mods["S2"]["board"] == MEM


def test_two_boards_that_both_fit_leave_the_module_unknown():
    boards = dict(BOARDS)
    boards[r"C:\x\Copy.PrjPcb"] = BOARDS[WIFI]
    raw = _raw(GOOD)
    raw["boards"].append(r"C:\x\Copy.PrjPcb")
    mods, _, result = _run(raw, boards)
    assert mods["W"]["board"] == "" and len(mods["W"]["candidates"]) == 2
    assert result["errors"]["board_unknown"] == 1


def test_each_end_carries_its_own_board_net():
    _, conns, _ = _run(_raw(GOOD))
    ends = conns[0]["ends"]
    assert [(e["designator"], e["board_net"]) for e in ends] == [("J13", "3V3"), ("P1", "3V3")]


# --- the checks -----------------------------------------------------------------

def test_a_good_system_has_no_errors_and_notes_the_rail_names():
    _, _, result = _run(_raw(GOOD))
    # the second memory module is left unmated on purpose (see below)
    assert {k: v for k, v in result["errors"].items() if v} == {"unmated": 1}, result
    assert result["notes"]["one_side_unused"] == 0
    assert result["notes"]["rails_named_differently"] >= 1
    # one 2.5 V rail feeding VPP and VDDSPD is noted, not an error
    assert result["notes"]["rails_joined"] == 1


def test_a_rail_meeting_ground_is_an_error():
    boards = dict(BOARDS)
    boards[WIFI] = _connectivity({"P1": ("PCIe", {"1": "SIG", "2": "GND", "3": "?"})})
    _, _, result = _run(_raw(GOOD), boards)
    assert result["errors"]["power_to_ground"] == 1
    entry = result["findings"]["power_to_ground"][0]
    assert {entry["a"], entry["b"]} == {"3V3", "GND"}
    assert entry["pins"] == ["J13.2", "P1.2"]
    assert result["errors"]["signals_joined"] == 0


def test_rails_of_different_voltages_meeting_are_an_error():
    boards = dict(BOARDS)
    boards[WIFI] = _connectivity({"P1": ("PCIe", {"1": "SIG", "2": "+5V", "3": "?"})})
    _, _, result = _run(_raw(GOOD), boards)
    assert result["errors"]["voltage_mismatch"] == 1


def test_two_signals_joined_through_another_board_are_an_error():
    raw = _raw(GOOD + [("", [("J13", "4", "M"), ("P1", "1", "W")])])
    boards = dict(BOARDS)
    boards[MAIN] = _connectivity({**{d: (c["comment"], {p["pin_number"]: p["net"] for p in c["pins"]})
                                     for d, c in ((c["designator"], c) for c in BOARDS[MAIN]["components"])},
                                  "J13": ("292443-1", {"1": "SIG", "2": "3V3", "3": "NetJ13_3", "4": "RESET"})})
    _, _, result = _run(raw, boards)
    assert result["errors"]["signals_joined"] == 1
    assert result["findings"]["signals_joined"][0]["joins"] == ["RESET", "SIG"]


def test_a_pin_on_no_net_meeting_a_used_one_is_a_note():
    boards = dict(BOARDS)
    boards[WIFI] = _connectivity({"P1": ("PCIe", {"1": "?", "2": "3V3", "3": "NetP1_3"})})
    _, _, result = _run(_raw(GOOD), boards)
    assert result["notes"]["one_side_unused"] == 1


def test_a_connector_with_no_connection_is_unmated():
    _, _, result = _run(_raw(GOOD))
    assert [u["designator"] for u in result["findings"]["unmated"]] == ["X1"]
    assert result["findings"]["unmated"][0]["module"] == "S2"


def test_a_long_list_is_cut_and_said_to_be():
    raw = _raw(GOOD)
    raw["components"] += [{"designator": f"J{i}", "comment": "c", "unique_id": _uid("Z", str(i))}
                          for i in range(30)]
    _, _, result = _run(raw)
    assert result["errors"]["unmated"] == 31
    assert len(result["findings"]["unmated"]) == 10 and result["truncated"]


@pytest.mark.parametrize("name,volts", [("3V3", 3.3), ("+5V", 5.0), ("IO_2V5", 2.5),
                                        ("VCC_12V", 12.0), ("1.8V", 1.8), ("VDD", None),
                                        ("DQ05", None)])
def test_the_voltage_a_name_states(name, volts):
    assert mb.voltage_of(name) == volts


# --- the tools ------------------------------------------------------------------

class _Mcp:
    def __init__(self):
        self.tools = {}

    def tool(self, *a, **k):
        def deco(fn):
            self.tools[fn.__name__] = fn
            return fn
        return deco


class _Bridge:
    def __init__(self, raw):
        self.raw = raw
        self.sent = []

    async def send_command_async(self, command, params, *a, **k):
        self.sent.append((command, dict(params)))
        if command == "project.multiboard_connections":
            return self.raw
        if command == "project.get_connectivity_batch":
            return BOARDS[params["project_path"]]
        raise AssertionError(command)


def _tools(monkeypatch, bridge):
    monkeypatch.setattr(tools_mb, "get_bridge", lambda: bridge)
    mcp = _Mcp()
    tools_mb.register_multiboard_tools(mcp)
    return mcp.tools


def test_the_audit_reads_each_board_once_for_every_connector(monkeypatch):
    bridge = _Bridge(_raw(GOOD))
    out = asyncio.run(_tools(monkeypatch, bridge)["proj_multiboard_audit"](project_path="p"))
    boards = [p for c, p in bridge.sent if c == "project.get_connectivity_batch"]
    assert [b["project_path"] for b in boards] == [MAIN, WIFI, MEM]
    assert boards[0]["designators"] == "J13~~J8~~P1~~X1"
    assert out["connections"] == len(GOOD)
    assert {k: v for k, v in out["errors"].items() if v} == {"unmated": 1}


def test_connections_page_and_name_each_module(monkeypatch):
    bridge = _Bridge(_raw(GOOD))
    out = asyncio.run(_tools(monkeypatch, bridge)["proj_multiboard_connections"](
        project_path="p", offset=1, limit=2))
    assert out["total"] == len(GOOD) and len(out["connections"]) == 2 and out["more"]
    assert {m["module"]: m["board"] for m in out["modules"]}["W"] == WIFI


def test_without_board_nets_no_board_is_read(monkeypatch):
    bridge = _Bridge(_raw(GOOD))
    out = asyncio.run(_tools(monkeypatch, bridge)["proj_multiboard_connections"](
        project_path="p", board_nets=False))
    assert [c for c, _ in bridge.sent] == ["project.multiboard_connections"]
    assert all(e["board_net"] == "" for c in out["connections"] for e in c["ends"])


def test_the_export_refuses_before_sending(monkeypatch, tmp_path):
    bridge = _Bridge({})
    export = _tools(monkeypatch, bridge)["proj_export_multiboard_step"]
    assert asyncio.run(export(output_path="rel.step"))["ok"] is False
    assert asyncio.run(export(output_path=str(tmp_path / "a.step"), format="stl"))["ok"] is False
    there = tmp_path / "b.step"
    there.write_text("x")
    assert "already there" in asyncio.run(export(output_path=str(there)))["reason"]
    assert bridge.sent == []


# --- the Altium side ------------------------------------------------------------

def test_the_handlers_are_routed():
    code = _src("Project.pas")
    assert "'multiboard_connections': Result := Proj_MultiboardConnections(" in code
    assert "'export_multiboard': Result := Proj_ExportMultiboard(" in code


def test_the_connections_come_from_the_compiled_model_only():
    body = _decommented(_body(_src("Project.pas"), "Proj_MultiboardConnections"))
    assert "SmartCompile(Project)" in body
    assert "Kind <> 'SdDoc'" in body and "Kind = 'PcbProject'" in body
    for member in ("DM_LogicalPartDesignator", "DM_PinNumber", "DM_PartUniqueId",
                   "DM_UniqueId", "DM_Nets(J)"):
        assert member in body
    assert not re.search(r"FileOpen|AssignFile|TFileStream|LoadFromFile", body)


def test_the_export_runs_only_on_an_assembly_in_front():
    body = _decommented(_body(_src("Project.pas"), "Proj_ExportMultiboard"))
    gate = body.index("SameText(Kind, 'MultiBoardAssembly')")
    run = body.index("RunProcess('MultiBoardAssembly:ExportPart')")
    assert gate < run
    assert body.index("AddStringParameter('FileName', OutputPath)") < run


def test_a_close_names_the_projects_of_a_multiboard_design_closed_with_it():
    body = _decommented(_body(_src("Project.pas"), "Proj_Close"))
    linked = body.index("Linked := ProjectsClosedWith(Workspace, ProjectPath)")
    close = body.index("RunProcess('WorkspaceManager:CloseObject')")
    assert linked < close
    assert "ClosedWith := PathsLinked(ClosedInstead, Linked, True)" in body
    assert "ClosedInstead := PathsLinked(ClosedInstead, Linked, False)" in body
    assert '"closed_with":' in body
