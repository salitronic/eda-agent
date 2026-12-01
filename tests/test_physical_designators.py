# SPDX-License-Identifier: Apache-2.0
# Copyright (c) 2026 George Saliba <george.saliba@salitronic.com>
# Copyright (c) 2026 Vincent Himpe
"""Each compiled component's designators on every sheet instance.

A compiled project holds one physical document per sheet, and one per
channel of a repeated sheet; each carries its own components, so a part
of a repeated sheet appears once per channel under that channel's
physical designator. proj_get_physical_designators walks those documents
(the walk GetCompiledDocs gives every compiled reader) and reads each
component's designators, and with pins the nets its pins join on that
copy of the sheet.

Every member is read through the interface that declares it: the
designators and the unique id on IComponent, the pin reads on the
INetItem that IComponent.DM_Pins hands out, the instance and channel on
IDocument. A member read through the wrong interface stops the script in
Altium, Try or not, so the test pins each read to its owner.
"""
from __future__ import annotations

import asyncio
import os
import re
import shutil
import subprocess
from pathlib import Path

import pytest

from eda_agent.tools import project as project_tools

from tests.pascal_source import load

_PROJECT = Path(__file__).resolve().parents[1] / "scripts" / "altium" / "Project.pas"

_ROUTINES = ("PhysWantedRead", "PhysHit", "PhysPinsJson", "PhysComponentJson",
             "Proj_GetPhysicalDesignators")

#: Each member the new routines read, and the interface that declares it.
_OWNERS = {
    "DM_FocusedProject": "IWorkspace",
    "DM_ProjectFullPath": "IProject",
    "DM_DocumentKind": "IDocument",
    "DM_ComponentCount": "IDocument",
    "DM_Components": "IDocument",
    "DM_FileName": "IDocument",
    "DM_PhysicalInstanceName": "IDocument",
    "DM_PhysicalInstancePath": "IDocument",
    "DM_ChannelPrefix": "IDocument",
    "DM_ChannelIndex": "IDocument",
    "DM_PhysicalDesignator": "IComponent",
    "DM_FullPhysicalDesignator": "IComponent",
    "DM_LogicalDesignator": "IComponent",
    "DM_FullLogicalDesignator": "IComponent",
    "DM_CalculatedDesignator": "IComponent",
    "DM_UniqueId": "IComponent",
    "DM_PinCount": "IComponent",
    "DM_Pins": "IComponent",
    "DM_PinNumber": "INetItem",
    "DM_PinName": "INetItem",
    "DM_FullPinName": "INetItem",
    "DM_FlattenedNetName": "INetItem",
}


def _units():
    return load(_PROJECT, minimum=40)


def _declared(body: str) -> dict[str, str]:
    """Parameter and local names of one routine, lower case, with their type."""
    head = body[:re.search(r"(?m)^Begin\b", body).start()]
    found: dict[str, str] = {}
    for names, kind in re.findall(r"(\w+(?:\s*,\s*\w+)*)\s*:\s*(\w+)", head):
        for name in re.split(r"\s*,\s*", names):
            found[name.lower()] = kind
    return found


# --- the Pascal ---------------------------------------------------------------

def test_the_action_is_dispatched():
    body = _units()["HandleProjectCommand"]
    assert ("'get_physical_designators': Result := "
            "Proj_GetPhysicalDesignators(Params, RequestId);") in body


def test_the_project_is_compiled_before_its_documents_are_walked():
    body = _units()["Proj_GetPhysicalDesignators"]
    assert "Project := FindProjectByPath(Workspace, ProjectPath)" in body
    assert "Else Project := Workspace.DM_FocusedProject;" in body
    assert "'NO_PROJECT'" in body
    compile_at = body.index("SmartCompile(Project);")
    walk_at = body.index("GetCompiledDocs(Project, DocCount, UsePhysical);")
    assert compile_at < walk_at < body.index("Doc := GetCompiledDoc(Project, I, UsePhysical);")
    assert "JsonBool('physical_documents', UsePhysical)" in body
    # Only sheets: a logical fallback must not list a board's parts.
    assert body.index("If Kind <> 'SCH' Then Continue;") < body.index("Doc.DM_ComponentCount")


def test_each_member_is_read_through_the_interface_that_declares_it():
    units = _units()
    seen = set()
    for name in _ROUTINES:
        body = units[name]
        types = _declared(body)
        code = body[re.search(r"(?m)^Begin\b", body).start():]
        for var, member in re.findall(r"\b(\w+)\.(DM_\w+)", code):
            assert member in _OWNERS, f"{name}: {var}.{member} has no known owner"
            assert types.get(var.lower()) == _OWNERS[member], (
                f"{name}: {member} is read through {var} ({types.get(var.lower())}),"
                f" not an {_OWNERS[member]}")
            seen.add(member)
    # Every member the reply needs is really read: the check above is not vacuous.
    assert seen == set(_OWNERS)


def test_the_document_gives_its_instance_channel_and_sheet():
    body = _units()["Proj_GetPhysicalDesignators"]
    for read, key in [("Instance := Doc.DM_PhysicalInstanceName", "'instance', Instance"),
                      ("InstancePath := Doc.DM_PhysicalInstancePath",
                       "'instance_path', InstancePath"),
                      ("ChanIdx := Doc.DM_ChannelIndex", "JsonInt('channel_index', ChanIdx)"),
                      ("Prefix := Doc.DM_ChannelPrefix", "'channel_prefix', Prefix"),
                      ("Sheet := Doc.DM_FileName", "'sheet', Sheet")]:
        assert f"Try {read}; Except Inc(Misses); End;" in body
        assert key in body
    assert "JsonRaw('components', '[' + Comps + ']')" in body
    assert "JsonInt('component_count', Listed)" in body


def test_the_component_gives_every_designator():
    body = _units()["PhysComponentJson"]
    for key, var in [("physical", "Physical"), ("full_physical", "FullPhysical"),
                     ("logical", "Logical"), ("full_logical", "FullLogical"),
                     ("calculated", "Calculated"), ("unique_id", "UniqueId")]:
        assert f"JsonStr('{key}', {var})" in body
    handler = _units()["Proj_GetPhysicalDesignators"]
    for member, var in [("DM_PhysicalDesignator", "Physical"),
                        ("DM_FullPhysicalDesignator", "FullPhysical"),
                        ("DM_LogicalDesignator", "Logical"),
                        ("DM_FullLogicalDesignator", "FullLogical")]:
        assert f"Try {var} := Comp.{member}; Except Inc(Misses); End;" in handler


def test_pins_come_only_when_asked_with_their_nets_on_that_copy():
    handler = _units()["Proj_GetPhysicalDesignators"]
    assert "WithPins := (PinsText = 'true') Or (PinsText = '1');" in handler
    comp = _units()["PhysComponentJson"]
    assert comp.index("If WithPins Then") < comp.index("PhysPinsJson(Comp, Misses)")
    pins = _units()["PhysPinsJson"]
    assert "Try Pin := Comp.DM_Pins(K); Except Pin := Nil; End;" in pins
    for key, var in [("pin", "PinNum"), ("name", "PinName"),
                     ("full_name", "FullName"), ("net", "Net")]:
        assert f"JsonStr('{key}', {var})" in pins
    assert "Try Net := Pin.DM_FlattenedNetName; Except Inc(Misses); End;" in pins


def test_the_filter_asks_all_four_designators_before_skipping():
    body = _units()["Proj_GetPhysicalDesignators"]
    gate = body.index("If Wanted.Count > 0 Then")
    skip = body.index("If Not (ByPhysical Or ByFullPhysical Or ByLogical Or ByFullLogical) "
                      "Then Continue;")
    for var, arg in [("ByPhysical", "Physical"), ("ByFullPhysical", "FullPhysical"),
                     ("ByLogical", "Logical"), ("ByFullLogical", "FullLogical")]:
        at = body.index(f"{var} := PhysHit(Wanted, Hit, {arg});")
        assert gate < at < skip
    assert skip < body.index("PhysComponentJson(Comp,")
    # A document with nothing asked for is left out; nothing asked lists all.
    assert "If (Wanted.Count > 0) And (Comps = '') Then Continue;" in body
    assert "If Hit.IndexOf(Wanted.Strings[I]) >= 0 Then Continue;" in body
    assert "JsonRaw('not_found', '[' + NotFound + ']')" in body
    assert body.index("Wanted := TStringList.Create;") < body.index("Finally") \
        < body.index("Wanted.Free;")


def test_the_helpers_come_before_their_caller():
    raw = _PROJECT.read_text(encoding="utf-8-sig")
    at = [raw.index(f"{kind} {name}(") for kind, name in [
        ("Procedure", "PhysWantedRead"), ("Function", "PhysHit"),
        ("Function", "PhysPinsJson"), ("Function", "PhysComponentJson"),
        ("Function", "Proj_GetPhysicalDesignators")]]
    assert at == sorted(at)
    assert at[-1] < raw.index("Function HandleProjectCommand(")


# --- the filter, compiled and run under Free Pascal ---------------------------

def _routine(code: str, name: str) -> str:
    start = re.search(rf"(?mi)^(?:Function|Procedure) {name}\b", code)
    assert start, f"missing routine {name}"
    end = re.search(r"(?m)^End;", code[start.start():])
    return code[start.start():start.start() + end.end()]


def test_the_designator_filter_runs(tmp_path):
    fpc = shutil.which("fpc")
    if not fpc:
        pytest.skip("Free Pascal Compiler (fpc) is not installed or not on PATH")
    code = _PROJECT.read_text(encoding="utf-8", errors="replace")
    program = "\n".join([
        "program phys;", "{$mode delphi}{$H+}", "uses SysUtils, Classes;",
        _routine(code, "PhysWantedRead"), "", _routine(code, "PhysHit"), "",
        "function B(X : Boolean) : String;",
        "begin if X then Result := 'true' else Result := 'false'; end;",
        "var W, H, E : TStringList; I : Integer;",
        "begin",
        "  W := TStringList.Create; H := TStringList.Create; E := TStringList.Create;",
        "  PhysWantedRead(' r1 ~~U2a~~~~r1~~ c3', W);",
        "  for I := 0 to W.Count - 1 do WriteLn('want ' + W[I]);",
        "  PhysWantedRead('', E);",
        "  WriteLn('empty ' + IntToStr(E.Count));",
        "  WriteLn(B(PhysHit(W, H, 'R1')));",
        "  WriteLn(B(PhysHit(W, H, 'u2A')));",
        "  WriteLn(B(PhysHit(W, H, 'R10')));",
        "  WriteLn(B(PhysHit(W, H, '')));",
        "  WriteLn(B(PhysHit(W, H, 'r1')));",
        "  WriteLn(B(PhysHit(W, H, ' c3 ')));",
        "  WriteLn('hit ' + IntToStr(H.Count));",
        "  for I := 0 to H.Count - 1 do WriteLn('hit ' + H[I]);",
        "end.",
    ])
    path = tmp_path / "phys.pas"
    path.write_text(program, encoding="utf-8")
    built = subprocess.run([fpc, "-O1", str(path)], cwd=tmp_path,
                           capture_output=True, text=True)
    assert built.returncode == 0, built.stdout[-3000:] + built.stderr[-2000:]
    exe = tmp_path / ("phys.exe" if os.name == "nt" else "phys")
    ran = subprocess.run([str(exe)], capture_output=True, text=True)
    assert ran.returncode == 0, ran.stdout + ran.stderr
    assert ran.stdout.splitlines() == [
        "want R1", "want U2A", "want C3",
        "empty 0",
        "true", "true", "false", "false", "true", "true",
        "hit 3", "hit R1", "hit U2A", "hit C3",
    ]


# --- the tool -----------------------------------------------------------------

class _Mcp:
    def __init__(self):
        self.tools = {}

    def tool(self, *a, **k):
        def register(fn):
            self.tools[fn.__name__] = fn
            return fn
        return register


class _Bridge:
    def __init__(self):
        self.sent = []

    async def send_command_async(self, command, params=None, timeout=None):
        self.sent.append((command, dict(params or {}), timeout))
        return {"project": "p", "documents": [], "component_count": 0}


def _call(monkeypatch, **kw):
    bridge = _Bridge()
    monkeypatch.setattr(project_tools, "get_bridge", lambda: bridge)
    mcp = _Mcp()
    project_tools.register_project_tools(mcp)
    out = asyncio.run(mcp.tools["proj_get_physical_designators"](**kw))
    return out, bridge.sent


def test_a_plain_call_asks_for_every_component(monkeypatch):
    out, sent = _call(monkeypatch)
    assert sent == [("project.get_physical_designators", {}, 180.0)]
    assert out["project"] == "p"


def test_the_designators_and_the_pins_flag_are_passed_on(monkeypatch):
    _, sent = _call(monkeypatch, project_path="C:\\work\\a.PrjPcb",
                    designators=["R1", " u2 ", "", "J3"], pins=True)
    (command, params, _timeout), = sent
    assert command == "project.get_physical_designators"
    assert params == {"project_path": "C:\\work\\a.PrjPcb",
                      "designators": "R1~~u2~~J3", "pins": "true"}


def test_no_pins_unless_asked(monkeypatch):
    _, sent = _call(monkeypatch, designators=["R1"])
    assert sent[0][1] == {"designators": "R1"}


def test_a_designator_holding_the_separator_is_refused(monkeypatch):
    out, sent = _call(monkeypatch, designators=["R1~~R2"])
    assert out["ok"] is False and "~~" in out["reason"]
    assert sent == []
