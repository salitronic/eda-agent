# SPDX-License-Identifier: Apache-2.0
# Copyright (c) 2026 George Saliba <george.saliba@salitronic.com>
# Copyright (c) 2026 Vincent Himpe
"""Embedded board arrays (#503): a turn on pcb_place_embedded_board, the
array in the generic layer (query / modify / delete), and the spacing named
as the pitch it is."""
import asyncio
import re
from pathlib import Path

import pytest

from eda_agent.lengths import BOARD_TYPES, board_type

ALTIUM = Path(__file__).resolve().parents[1] / "scripts" / "altium"


def _code(name):
    return (ALTIUM / name).read_text(encoding="utf-8", errors="replace")


def _routine(code, name):
    start = re.search(rf"(?m)^(Function|Procedure) {name}\b", code)
    assert start, f"missing {name}"
    end = re.search(r"(?m)^End;", code[start.start():])
    body = code[start.start():start.start() + end.end()]
    # comments out, strings kept
    return re.sub(r"'(?:''|[^'])*'|\{[^}]*\}|//[^\n]*",
                  lambda m: m[0] if m[0].startswith("'") else " ", body, flags=re.S)


# ---------------------------------------------------------------- the type
def test_the_resolver_names_the_array_both_ways():
    utils = _code("Utils.pas")
    resolver = _routine(utils, "ObjectTypeFromStringPCB")
    for word in ("embeddedboardobject", "embeddedboard", "mbeddedboardobject", "mbeddedboard"):
        assert re.search(rf"N = '{word}'\s+Then Result := eEmbeddedBoardObject", resolver), word
    assert "eEmbeddedBoardObject" in _routine(utils, "PCBObjectTypeNames")
    assert re.search(r"eEmbeddedBoardObject Then Result := 'embedded_board'",
                     _routine(utils, "ObjectIDToObjectName"))


def test_every_spelling_resolves_through_the_real_resolver(tmp_path):
    """Compiled with Free Pascal: the leading 'e' a caller may drop is also
    the first letter of the name (the ellipse trap, #76)."""
    import os
    import shutil
    import subprocess
    fpc = shutil.which("fpc")
    if not fpc:
        pytest.skip("Free Pascal Compiler (fpc) is not installed or not on PATH")
    resolver = _routine(_code("Utils.pas"), "ObjectTypeFromStringPCB")
    kinds = sorted(set(re.findall(r"Result\s*:=\s*(e\w+Object)", resolver)))
    spellings = ["eEmbeddedBoardObject", "EmbeddedBoardObject", "eEmbeddedBoard",
                 "embedded_board", "Embedded Board", "embeddedboard"]
    program = "\n".join([
        "program resolve;", "{$mode delphi}", "uses SysUtils;",
        "const " + " ".join(f"{k} = {i};" for i, k in enumerate(kinds, 1)),
        "function NormalizeTypeName(S: String): String;",
        "begin Result := LowerCase(StringReplace(StringReplace(StringReplace(S, ' ', '', [rfReplaceAll]),"
        " '_', '', [rfReplaceAll]), '-', '', [rfReplaceAll]));",
        "  if (Length(Result) > 1) and (Result[1] = 'e') then Result := Copy(Result, 2, Length(Result)); end;",
        resolver,
        "begin",
        *[f"  Writeln('{w}|', ObjectTypeFromStringPCB('{w}'));" for w in spellings],
        "  Writeln('want|', eEmbeddedBoardObject);",
        "end.",
    ])
    (tmp_path / "resolve.pas").write_text(program, encoding="utf-8")
    built = subprocess.run([fpc, "resolve.pas"], cwd=tmp_path, capture_output=True, text=True)
    assert built.returncode == 0, built.stdout + built.stderr
    exe = tmp_path / ("resolve.exe" if os.name == "nt" else "resolve")
    got = dict(line.split("|") for line in subprocess.run(
        [str(exe)], capture_output=True, text=True).stdout.splitlines())
    want = got.pop("want")
    assert got == {w: want for w in spellings}


def test_the_client_takes_it_for_a_board_type():
    assert "embeddedboard" in BOARD_TYPES
    for spelling in ("eEmbeddedBoardObject", "embedded_board", "EmbeddedBoard"):
        assert board_type(spelling), spelling


# ---------------------------------------------------------------- its fields
FIELDS = ("DocumentPath", "RowCount", "ColCount", "RowSpacing", "ColSpacing")


def test_the_array_fields_belong_to_the_array_only():
    gen = _code("PCBGeneric.pas")
    owner = _routine(gen, "ExtraPCBPropertyOwner")
    for f in FIELDS:
        assert re.search(rf"PropName = '{f}'[^;]*Then Result := 10", owner, flags=re.S), f
    fits = _routine(gen, "ExtraPCBPropertyFits")
    assert re.search(r"\(Owner = 10\) And \(Oid = eEmbeddedBoardObject\)", fits)


def test_the_array_fields_are_read_from_the_array():
    get = _routine(_code("PCBGeneric.pas"), "PCBGetExtra")
    branch = get[get.index("ExtraPCBPropertyOwner(PropName) = 10"):]
    branch = branch[:branch.index("Exit;")]
    for member in ("Emb.DocumentPath", "Emb.RowCount", "Emb.ColCount",
                   "CoordToMilsF(Emb.RowSpacing)", "CoordToMilsF(Emb.ColSpacing)"):
        assert member in branch, member


def test_a_bad_count_spacing_or_path_is_refused_before_anything_is_written():
    put = _routine(_code("PCBGeneric.pas"), "PCBSetExtra")
    branch = put[put.index("If Owner = 10 Then"):]
    branch = branch[:branch.index("Else If Owner = 9 Then")]
    first_write = branch.index("Emb := Obj;")
    guards = branch[:first_write]
    assert re.search(r"'DocumentPath'\)\s+And\s+\(Trim\(Value\) = ''\)\s+Then Exit", guards)
    assert re.search(r"'ColCount'\)\)\s+And\s+\(N < 1\)\s+Then Exit", guards)
    assert re.search(r"'ColSpacing'\)\)\s+And\s+\(F <= 0\)\s+Then Exit", guards)
    assert "MilsToCoordF(F)" in branch[first_write:]
    kinds = _routine(_code("PCBGeneric.pas"), "PCBSetExtra")
    assert re.search(r"IsText :=[^;]*'DocumentPath'", kinds, flags=re.S)
    assert re.search(r"IsInt :=[^;]*'RowCount'[^;]*'ColCount'", kinds, flags=re.S)


def test_the_pitch_is_a_length():
    assert re.search(r"'RowSpacing'\) Or \(PropName = 'ColSpacing'\)",
                     _routine(_code("PCBGeneric.pas"), "IsLengthProperty"))
    from eda_agent import lengths
    names = [v for v in vars(lengths).values() if isinstance(v, frozenset) and "Width" in v]
    assert names and all({"RowSpacing", "ColSpacing"} <= n for n in names)


def test_the_property_list_names_the_fields():
    listed = _routine(_code("PCBGeneric.pas"), "KnownPCBPropertyList")
    for f in FIELDS:
        assert f in listed, f


def test_the_array_has_a_position():
    pos = _routine(_code("PCBGeneric.pas"), "PCBPrimitivePos")
    branch = pos[pos.index("Oid = eEmbeddedBoardObject"):]
    assert re.search(r"If WantY Then Result := Emb\.YLocation Else Result := Emb\.XLocation;", branch)
    assert "Found := True" in branch[:branch.index("End")]


# ---------------------------------------------------------------- its turn
def test_only_quarter_turns_are_taken():
    qt = _routine(_code("Utils.pas"), "IsQuarterTurn")
    assert "IsFloatStr(S)" in qt
    assert re.search(r"\(F = 0\) Or \(F = 90\) Or \(F = 180\) Or \(F = 270\)", qt)
    put = _routine(_code("PCBGeneric.pas"), "SetEmbeddedBoardRotation")
    assert put.index("If Not IsQuarterTurn(Value) Then Exit;") < put.index("Emb.Rotation :=")


def test_the_generic_rotation_reaches_the_array_through_its_own_routines():
    gen = _code("PCBGeneric.pas")
    get = _routine(gen, "GetPCBProperty")
    assert re.search(r"Oid = eEmbeddedBoardObject Then Result := EmbeddedBoardRotation\(Obj\)", get)
    assert re.search(r"Oid = eEmbeddedBoardObject Then Result := EmbeddedBoardMirror\(Obj\)", get)
    put = _routine(gen, "SetPCBProperty")
    assert re.search(r"If Not SetEmbeddedBoardRotation\(Obj, Value\) Then Refused := True", put)
    # the unproven member lives in the two helpers only
    for name in ("GetPCBProperty", "SetPCBProperty", "PCBGetExtra", "PCBSetExtra"):
        assert "Emb.Rotation" not in _routine(gen, name), name


def test_the_placer_checks_the_turn_first_and_reads_it_back():
    body = _routine(_code("PCB.pas"), "PCB_PlaceEmbeddedBoard")
    check = body.index("Not IsQuarterTurn(RotStr)")
    assert check < body.index("PCBObjectFactory(eEmbeddedBoardObject")
    assert "'INVALID_PARAM'" in body[check:check + 300]
    assert body.index("If RotStr <> '' Then SetEmbeddedBoardRotation(Emb, RotStr);") < body.index("Board.AddPCBObject(Emb)")
    assert re.search(r"If RotStr <> '' Then RotReply := ',\"rotation\":' \+ EmbeddedBoardRotation\(Emb\)", body)
    assert "+ RotReply + '}'" in body


# ---------------------------------------------------------------- the tool
class _Bridge:
    def __init__(self):
        self.sent = []

    async def send_command_async(self, cmd, params, **kw):
        self.sent.append((cmd, params))
        return {"success": True}


def _tool(monkeypatch):
    from eda_agent.tools import pcb
    bridge = _Bridge()
    monkeypatch.setattr(pcb, "get_bridge", lambda: bridge)
    tools = {}

    class _Server:
        def tool(self, *a, **k):
            def keep(fn):
                tools[fn.__name__] = fn
                return fn
            return keep

        def __getattr__(self, name):
            return lambda *a, **k: (lambda fn: fn)

    pcb.register_pcb_tools(_Server())
    return tools["pcb_place_embedded_board"], bridge


@pytest.mark.parametrize("bad", [45, 360, -90, 1])
def test_the_tool_refuses_a_turn_that_is_not_a_quarter(monkeypatch, bad):
    fn, bridge = _tool(monkeypatch)
    out = asyncio.run(fn(child_path="C:\\b.PcbDoc", x=0, y=0, rotation=bad))
    assert out["success"] is False and "0, 90, 180 or 270" in out["error"]
    assert bridge.sent == []


@pytest.mark.parametrize("turn", [0, 90, 180, 270])
def test_the_tool_sends_a_quarter_turn(monkeypatch, turn):
    fn, bridge = _tool(monkeypatch)
    asyncio.run(fn(child_path="C:\\b.PcbDoc", x=0, y=0, rotation=turn))
    assert bridge.sent[0][1]["rotation"] == str(turn)


def test_no_turn_sends_none(monkeypatch):
    fn, bridge = _tool(monkeypatch)
    asyncio.run(fn(child_path="C:\\b.PcbDoc", x=0, y=0))
    assert "rotation" not in bridge.sent[0][1]


def test_the_spacing_is_named_the_pitch(monkeypatch):
    fn, _ = _tool(monkeypatch)
    doc = fn.__doc__
    assert "Pitch, cell to cell" in doc
    assert "Gap between array cells" not in doc
