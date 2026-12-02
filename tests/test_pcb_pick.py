# SPDX-License-Identifier: Apache-2.0
# Copyright (c) 2026 George Saliba <george.saliba@salitronic.com>
# Copyright (c) 2026 Vincent Himpe <vincent.himpe@gmail.com>
"""The person at Altium picks a point or an object, and the reply says what.

``pcb.pick`` asks the board or the PCB library in front: ChooseLocation waits
for a click on a point, GetObjectAtCursor for a click on an object, and
GetObjectAtXYAskUserIfAmbiguous gives the object at a point, asking the user
only when several are there. Two of the three wait for the user, so the
handler takes the document in front and nothing else (a board behind another
document cannot be clicked), checks everything it can before it waits, and
describes a picked object only through the readers that ask a member of the
kinds that carry it: a member the object lacks would stop the script.

The kind vocabulary is lifted out of the scripts and run under Free Pascal,
so what the tool documents is what the handler takes, and the type name a
reply gives resolves back to the same object kind in obj_query.
"""
from __future__ import annotations

import asyncio
import os
import re
import shutil
import subprocess
from pathlib import Path

import pytest

from eda_agent import safety
from eda_agent.tools import bulk
from eda_agent.tools import pcb as pcb_tools
from eda_agent.tools.metadata import READONLY, interaction_of

from tests.pascal_source import load

SCRIPTS = Path(__file__).resolve().parents[1] / "scripts" / "altium"
_PCB = SCRIPTS / "PCB.pas"


def _fn(name):
    return load(_PCB)[name]


# ---------------------------------------------------------------- routing ---

def test_the_command_is_routed():
    assert "'pick':                    Result := PCB_Pick(Params, RequestId);" in \
        _PCB.read_text(encoding="utf-8")


def test_a_pick_changes_nothing_and_claims_no_document():
    """A read-only verb runs in read-only mode and leaves the netlist cache;
    a read-only tool claims no document from another session."""
    assert safety.command_is_read_only("pcb.pick")
    assert safety.command_only_looks("pcb.pick")
    rules = (SCRIPTS / "StatusForm.pas").read_text(encoding="utf-8")
    assert "Or (Verb = 'pick')" in rules
    assert interaction_of("pcb_pick") == READONLY


def test_a_pick_is_never_gathered_into_a_bulk_request():
    """Each pick waits for its own click."""
    async def pcb_pick(action: str = "object"):
        return {}
    assert not bulk.takes_items("pcb_pick", pcb_pick)


# ------------------------------------------------- the document in front ---

def test_only_the_document_in_front_is_asked():
    body = _fn("PCB_Pick")
    kind = body.index("Kind := PkFocusedKind(0);")
    lib = body.index("PcbLib := PCBServer.GetCurrentPCBLibrary;")
    own = body.index("Board := PcbLib.Board;")
    board = body.index("Board := GetPCBBoardAnywhere(0);")
    assert kind < lib < own < board
    assert body.index("IsLib := Kind = 'PCBLIB';") < lib
    # the board lookup runs only while a board is focused ...
    assert re.search(r"Else If Kind = 'PCB' Then\s+Begin\s+Board := GetPCBBoardAnywhere\(0\);",
                     body)
    assert body.count("GetPCBBoardAnywhere") == 1
    # ... and a board it hands back that is not the focused document is no
    # board at all: its fallback can answer from one that is not in front
    same = body.index("If UpperCase(DocPath) <> UpperCase(CurrentFocusedDocPath(0)) "
                      "Then Board := Nil;")
    assert board < body.index("Try DocPath := Board.FileName;", board) < same
    refuse = body.index("If Board = Nil Then", same)
    assert body.index("'NO_PCB'", refuse) > refuse


def test_the_kind_is_read_without_a_server():
    """PCBServer is named only after the DM layer said PCB or PCBLIB: with
    no PCB server loaded, naming it raises a modal no Try catches."""
    body = _fn("PkFocusedKind")
    assert "Doc := Workspace.DM_FocusedDocument;" in body
    assert "Result := UpperCase(Doc.DM_DocumentKind);" in body
    assert "PCBServer" not in body
    handler = _fn("PCB_Pick")
    assert handler.index("PkFocusedKind(0)") < handler.index("PCBServer.")


# ---------------------------------------------- checked before the wait ---

def test_every_refusal_comes_before_anything_waits_for_the_user():
    body = _fn("PCB_Pick")
    first_wait = min(body.index("Board.ChooseLocation("),
                     body.index("Board.GetObjectAtCursor("),
                     body.index("Board.GetObjectAtXYAskUserIfAmbiguous("))
    for code in ("'BAD_ACTION'", "'NO_PCB'", "'BAD_KINDS'", "'MISSING_PARAM'"):
        assert body.index(code) < first_wait, code


def test_object_at_needs_a_point_that_reads_as_a_number():
    body = _fn("PCB_Pick")
    check = body.index("If (Not IsFloatStr(XStr)) Or (Not IsFloatStr(YStr)) Then")
    assert body.index("'MISSING_PARAM'", check) > check
    assert check < body.index("X := MilsToCoordF(StrToFloatDef(XStr, 0));")


def test_a_cancelled_location_says_so():
    body = _fn("PCB_Pick")
    call = body.index("Picked := Board.ChooseLocation(X, Y, Prompt);")
    test = body.index("If Picked Then", call)
    assert body.index('"cancelled":false', test) < body.index('"cancelled":true', test)


def test_the_object_set_is_built_from_the_kinds_asked():
    body = _fn("PCB_Pick")
    assert "If Started Then ObjSet := SetUnion(ObjSet, MkSet(Oid))" in body
    assert "Else ObjSet := MkSet(Oid);" in body
    assert "Board.GetObjectAtCursor(ObjSet, AllLayers, Prompt)" in body
    assert re.search(r"GetObjectAtXYAskUserIfAmbiguous\(X, Y, ObjSet, AllLayers,\s+"
                     r"eEditAction_Select\)", body)


# --------------------------------------------------- a picked object ---

def test_a_picked_object_is_used_only_after_the_nil_test():
    body = _fn("PCB_Pick")
    nil = body.rindex("If Prim = Nil Then")
    assert body.index("PkObjectJson(Board, Prim)") > nil
    assert body.count("PkObjectJson(") == 1


def test_a_picked_object_is_read_only_through_the_guarded_readers():
    """GetPCBProperty and PCBPrimitivePos ask each member only of the kinds
    that carry it. Read directly, only the base members every walk reads."""
    body = _fn("PkObjectJson")
    direct = set(re.findall(r"\bPrim\.(\w+)", body))
    assert direct == {"ObjectId", "InComponent", "InPolygon", "InDimension"}, direct
    assert "GetPCBProperty(Prim, 'BoundsLeft')" in body
    assert "PCBPrimitivePos(Prim, False, Found)" in body


def test_the_owner_flags_are_not_read_of_a_component():
    body = _fn("PkObjectJson")
    guard = body.index("If Oid <> eComponentObject Then")
    assert guard < body.index("Prim.InComponent")
    assert guard < body.index("Prim.InDimension")


def test_a_net_is_read_only_of_a_kind_that_carries_one():
    body = _fn("PkObjectJson")
    assert re.search(r"If PkHasNet\(Oid\) Then\s+S := S \+ ',' \+ "
                     r"JsonStr\('net', GetPCBProperty\(Prim, 'Net'\)\);", body)


def test_the_filter_is_the_box_as_the_generic_query_prints_it():
    body = _fn("PkObjectJson")
    left = body.index("Lb := GetPCBProperty(Prim, 'BoundsLeft');")
    bottom = body.index("Bb := GetPCBProperty(Prim, 'BoundsBottom');")
    filt = body.index("'BoundsLeft=' + Lb + '|BoundsBottom=' + Bb")
    assert left < filt and bottom < filt


# ------------------------------------------- the vocabulary, run in fpc ---

_TYPES = ["eTrackObject", "ePadObject", "eViaObject", "eComponentObject",
          "eArcObject", "eFillObject", "eTextObject", "ePolyObject",
          "eRegionObject", "eRuleObject", "eDimensionObject",
          "eConnectionObject", "eComponentBodyObject", "eSplitPlaneObject",
          "eEmbeddedBoardObject"]


def _routine(name: str, unit: str) -> str:
    code = (SCRIPTS / unit).read_text(encoding="utf-8", errors="replace")
    start = re.search(rf"(?m)^Function {name}\b", code)
    assert start, f"missing {name}"
    end = re.search(r"(?m)^End;", code[start.start():])
    body = code[start.start():start.start() + end.end()]
    return re.sub(r"'(?:''|[^'])*'|\{[^}]*\}|//[^\n]*",
                  lambda m: m[0] if m[0].startswith("'") else " ", body, flags=re.S)


def _documented_kinds() -> list[str]:
    src = Path(pcb_tools.__file__).read_text(encoding="utf-8")
    start = src.index("async def pcb_pick(")
    text = src[start:src.index('"""', src.index('"""', start) + 3)]
    listed = text[text.index("text with commas:") + len("text with commas:"):
                  text.index("Default:", text.index("text with commas:"))]
    return [k.strip(" .\n") for k in re.split(r",\s*", listed.strip()) if k.strip(" .\n")]


def _run(tmp_path, names):
    fpc = shutil.which("fpc")
    if not fpc:
        pytest.skip("Free Pascal Compiler (fpc) is not installed or not on PATH")
    consts = "const " + " ".join(f"{t} = {i};" for i, t in enumerate(_TYPES, 1))
    lines = []
    for n in names:
        lines.append(
            f"  o := ObjectTypeFromStringPCB('{n}');"
            f" WriteLn('{n}|', o, '|', PkKindAllowed(o), '|', PkTypeName(o), '|',"
            f" ObjectTypeFromStringPCB(PkTypeName(o)), '|',"
            f" ObjectTypeFromStringPCB(ObjectIDToObjectName(o)), '|', PkHasNet(o));")
    for i in range(1, len(_TYPES) + 1):
        lines.append(f"  WriteLn('#{i}|', PkKindAllowed({i}), '|', PkHasNet({i}));")
    program = "\n".join([
        "program pickkinds;", "{$mode delphi}", "uses SysUtils;", consts,
        "function StringReplace(S, Old, New : String; Flags : Integer) : String;",
        "begin Result := SysUtils.StringReplace(S, Old, New, [rfReplaceAll]); end;",
        _routine("NormalizeTypeName", "Utils.pas"),
        _routine("ObjectTypeFromStringPCB", "Utils.pas"),
        _routine("ObjectIDToObjectName", "Utils.pas"),
        _routine("PkKindAllowed", "PCB.pas"),
        _routine("PkHasNet", "PCB.pas"),
        _routine("PkTypeName", "PCB.pas"),
        "var o : Integer;", "begin", *lines, "end.",
    ])
    path = tmp_path / "pickkinds.pas"
    path.write_text(program, encoding="utf-8")
    built = subprocess.run([fpc, str(path)], cwd=tmp_path, capture_output=True, text=True)
    assert built.returncode == 0, built.stdout + built.stderr
    exe = tmp_path / ("pickkinds.exe" if os.name == "nt" else "pickkinds")
    ran = subprocess.run([str(exe)], capture_output=True, text=True)
    assert ran.returncode == 0, ran.stderr
    return [line.split("|") for line in ran.stdout.splitlines()]


def test_every_documented_kind_is_taken_and_its_reply_names_resolve_back(tmp_path):
    names = _documented_kinds()
    assert len(names) == 13, names
    rows = {r[0]: r for r in _run(tmp_path, names + ["rule", "net", "bogus"])}
    for n in names:
        _, oid, allowed, type_name, back, kind_back, _ = rows[n]
        assert allowed == "TRUE", n
        # object_type and kind, as the reply gives them, are the same kind
        # to obj_query and to the kinds argument of the next pick
        assert type_name.startswith("e") and back == oid, (n, type_name, back)
        assert kind_back == oid, (n, kind_back)
    for n in ("rule", "net", "bogus"):
        assert rows[n][2] == "FALSE", n


def test_only_a_pickable_kind_carries_a_net(tmp_path):
    rows = [r for r in _run(tmp_path, []) if r[0].startswith("#")]
    assert len(rows) == len(_TYPES)
    for tag, allowed, has_net in rows:
        if has_net == "TRUE":
            assert allowed == "TRUE", tag
    nets = {_TYPES[int(tag[1:]) - 1] for tag, _, has_net in rows if has_net == "TRUE"}
    assert "eTrackObject" in nets and "ePadObject" in nets
    assert "eComponentObject" not in nets and "eTextObject" not in nets


def test_the_refusal_lists_the_kinds_the_tool_documents():
    body = _fn("PCB_Pick")
    msg = body[body.index("'Not a kind a pick returns: '"):body.index("Exit;", body.index("'BAD_KINDS'"))]
    listed = re.findall(r"[a-z_]+", "".join(re.findall(r"'([^']*)'", msg)).split("Kinds:", 1)[1])
    assert listed == _documented_kinds()


def test_the_default_set_is_every_kind_but_ratsnest_and_planes():
    body = _fn("PCB_Pick")
    m = re.search(r"If Not Started Then\s+ObjSet := MkSet\(([^)]*)\);", body)
    assert m, "no default set"
    default = {t.strip() for t in m.group(1).split(",")}
    allowed = set(re.findall(r"Oid = (e\w+)", _fn("PkKindAllowed")))
    assert default == allowed - {"eConnectionObject", "eSplitPlaneObject"}


# --------------------------------------------------------------- the tool ---

def _register(monkeypatch, sent):
    tools = {}

    class _Mcp:
        def tool(self, *a, **k):
            def reg(fn):
                tools[fn.__name__] = fn
                return fn
            return reg

        def __getattr__(self, n):
            return lambda *a, **k: (lambda fn: fn)

    class _Bridge:
        async def send_command_async(self, command, params=None, timeout=None):
            sent.append((command, params, timeout))
            return {"success": True}

    monkeypatch.setattr(pcb_tools, "get_bridge", lambda: _Bridge(), raising=False)
    pcb_tools.register_pcb_tools(_Mcp())
    return tools


def test_a_location_pick_waits_long_for_the_click(monkeypatch):
    sent = []
    tools = _register(monkeypatch, sent)
    asyncio.run(tools["pcb_pick"](action="location", prompt="Click the corner"))
    assert sent == [("pcb.pick", {"action": "location", "prompt": "Click the corner"},
                     120.0)]


def test_the_wait_is_the_one_asked_for(monkeypatch):
    sent = []
    tools = _register(monkeypatch, sent)
    asyncio.run(tools["pcb_pick"](timeout_s=300))
    assert sent == [("pcb.pick", {"action": "object"}, 300.0)]


def test_kinds_go_as_text_from_a_list_or_text(monkeypatch):
    sent = []
    tools = _register(monkeypatch, sent)
    asyncio.run(tools["pcb_pick"](kinds=["pad", " via "]))
    asyncio.run(tools["pcb_pick"](kinds='["track", "arc"]'))
    asyncio.run(tools["pcb_pick"](kinds="component"))
    assert [p["kinds"] for _, p, _ in sent] == ["pad,via", "track,arc", "component"]


def test_object_at_sends_its_point_and_refuses_without_one(monkeypatch):
    sent = []
    tools = _register(monkeypatch, sent)
    out = asyncio.run(tools["pcb_pick"](action="object_at", x=100.0))
    assert out["error"] == "MISSING_PARAM" and sent == []
    asyncio.run(tools["pcb_pick"](action="object_at", x=1234.5, y=-20))
    assert sent[0][1] == {"action": "object_at", "x": "1234.5000", "y": "-20.0000"}


def test_a_point_is_sent_only_for_object_at(monkeypatch):
    sent = []
    tools = _register(monkeypatch, sent)
    asyncio.run(tools["pcb_pick"](action="object", x=1.0, y=2.0))
    assert "x" not in sent[0][1] and "y" not in sent[0][1]


def test_an_unknown_action_sends_nothing(monkeypatch):
    sent = []
    tools = _register(monkeypatch, sent)
    out = asyncio.run(tools["pcb_pick"](action="drag"))
    assert out["error"] == "BAD_ACTION" and sent == []
