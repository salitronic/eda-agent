# SPDX-License-Identifier: Apache-2.0
# Copyright (c) 2026 George Saliba <george.saliba@salitronic.com>
"""A schematic property must only be read off a type that has it.

Reported as issue #22 by zacky0904 on AD25: obj_query with
``object_type="ePort"`` and ``Orientation`` among the properties opened an
"Undeclared identifier: Orientation" dialog and stalled the polling loop
instead of returning a tool error.

Text and Orientation are not on the base ISch_GraphicalObject. ISch_Port
names itself with Name, and carries its direction in Style. The scripting
reference corroborates that twice: PlaceAPort.pas builds a Port from Name,
Style, IOType, Alignment and Width and never touches Text or Orientation,
and ReplaceSchObjects.pas reads a cross-sheet connector's Orientation
precisely in order to MAP it onto Port.Style.

WHY IT CANNOT BE CAUGHT. An undeclared identifier is surfaced by the
script engine as a modal before any surrounding Try/Except runs. The same
engine behaviour defeated Try/Except around StrToFloat and around the
response-file create. Guarding after the fact is not available here, so
the access has to be gated before it happens.
"""
from __future__ import annotations

import os
import re
from pathlib import Path

import pytest

GENERIC = Path(__file__).parent.parent / "scripts" / "altium" / "Generic.pas"
MAIN = Path(__file__).parent.parent / "scripts" / "altium" / "Main.pas"


def _source() -> str:
    return GENERIC.read_text(encoding="utf-8", errors="replace")


def _decommented(text: str) -> str:
    text = re.sub(r"\{[^}]*\}", " ", text, flags=re.S)
    return re.sub(r"//.*", " ", text)


@pytest.mark.parametrize("prop", ["Text", "Orientation", "IsHidden"])
def test_the_access_is_gated_by_type(prop):
    """Every read and write of these goes through a type check."""
    code = _decommented(_source())
    guard = {"Text": "SchObjectHasText", "Orientation": "SchObjectHasOrientation",
             "IsHidden": "SchObjectHasIsHidden"}[prop]

    # \bObj\. and not just Obj\. : PowerObj.Orientation is a TYPED local
    # where the access is already correct, and matching it flagged code
    # that was never in question. Same substring trap as the undeclared
    # local lint rule.
    accesses = [m.start()
                for m in re.finditer(r"\bObj\." + prop + r"\b", code)]
    assert accesses, f"no Obj.{prop} access found; has the getter moved?"

    # SchQuickRead reads by a code, and its type check is where the code is
    # given out: test_a_quick_code_is_given_only_behind_its_type_check.
    quick = code.index("Function SchQuickRead(")
    quick_end = code.index("\nEnd;", quick)

    for at in accesses:
        if quick < at < quick_end:
            continue
        window = code[max(0, at - 400):at]
        assert guard in window or "ObjectId" in window, (
            f"Obj.{prop} at offset {at} is reached without a type check. "
            f"On a type that lacks it this raises an undeclared identifier, "
            f"which is a modal that stalls the polling loop and which "
            f"Try/Except cannot contain")


_QUICK_GUARDS = {"110": ("Text", "If SchObjectHasText(Obj) Then"),
                 "111": ("Name", "If SchObjectHasName(Obj) Then"),
                 "112": ("Designator", "If Obj.ObjectId = ePin Then"),
                 "120": ("IsHidden", "If SchObjectHasIsHidden(Obj) Then"),
                 "121": ("Orientation", "If SchObjectHasOrientation(Obj) Then")}


def _quick(name: str) -> str:
    code = _decommented(_source())
    start = code.index(f"Function {name}(")
    return code[start:code.index("\nEnd;", start)]


@pytest.mark.parametrize("number", sorted(_QUICK_GUARDS))
def test_a_quick_code_is_given_only_behind_its_type_check(number):
    """SchQuickRead reads Obj.<member> for a code with no check of its own,
    so the code must be given only to a type that has the member."""
    member, guard = _QUICK_GUARDS[number]
    giver = _quick("SchQuickCode")
    given = [m.start() for m in re.finditer(rf"Result := {number}\b", giver)]
    assert len(given) == 1, number
    assert re.search(re.escape(guard) + rf"\s+Result := {number};", giver), number
    reader = _quick("SchQuickRead")
    assert re.search(rf"Code = {number} Then(?:\s+Begin\s+If|\s+Result :=)[^;]*\bObj\.{member}\b",
                     reader), number
    # Each member is read under one code only.
    assert len(re.findall(rf"\bObj\.{member}\b", reader)) == 1, member


def test_the_quick_reader_is_handed_only_codes_the_giver_gave():
    """A code reaches SchQuickRead from the list SchQuickCode filled for the
    object's own type, and that list is filled again when the type differs."""
    code = _decommented(_source())
    calls = re.findall(r"SchQuickRead\(([^)]*)\)", code)
    assert sorted(calls) == ["Obj : ISch_GraphicalObject; Code : Integer",
                             "Obj, Extra", "Obj, Extra"]
    for walk, kept in (("QueryObjectBody", "GateId"), ("MatchesSplitFilter", "FilterId")):
        body = _quick(walk)
        assert f"If (Id <> {kept}) Or (Gates.Count <> Names.Count) Then" in body, walk
        fill = body.index("SchQuickCode(Obj, Names[I], Gate,")
        assert fill < body.index(f"{kept} := Id;") < body.index("Extra := StrToInt(Extras[I]);")
        assert "If Extra > 100 Then" in body, walk
    giver = _quick("SchQuickCode")
    assert "If (Gate = 0) Or (Extra <> 0) Then Exit;" in giver


def test_a_port_is_excluded():
    """The reported type. Text is absent on ISch_Port."""
    code = _source()
    start = code.index("Function SchObjectHasText")
    body = code[start:code.index("\nEnd;", start)]
    assert "ePort" in body, (
        "SchObjectHasText does not exclude ePort, which is the type the "
        "report reproduced against")


#: Object type constant -> the interface it is, for the Orientation list.
_ORIENTATION_TYPES = {
    "eSchComponent": "ISch_Component", "eNetLabel": "ISch_NetLabel",
    "ePowerObject": "ISch_PowerObject",
    "eCrossSheetConnector": "ISch_CrossSheetConnector", "ePin": "ISch_Pin",
    "eParameter": "ISch_Parameter", "eDesignator": "ISch_Designator",
    "eLabel": "ISch_Label", "eNoERC": "ISch_NoERC",
    "eParameterSet": "ISch_ParameterSet", "eProbe": "ISch_Probe",
    "eSheetName": "ISch_SheetName", "eSheetFileName": "ISch_SheetFileName",
    "eSymbol": "ISch_Symbol",
}


def test_orientation_is_allowed_only_on_types_whose_interface_has_it():
    """A list of the types WITHOUT it let a sheet symbol through, and
    obj_modify Orientation=1 on one halted the bridge (2026-10-30). The
    list now names the types WITH it; test_orientation_matches_the_sdk
    checks each against the SDK."""
    code = _decommented(_source())
    start = code.index("Function SchObjectHasOrientation")
    body = code[start:code.index("\nEnd;", start)]
    allowed = set(re.findall(r"Id = (e\w+)", body))
    assert allowed == set(_ORIENTATION_TYPES), sorted(allowed ^ set(_ORIENTATION_TYPES))
    assert re.search(r"Result := False;\s*If Obj = Nil Then Exit;", body)
    for absent in ("eSheetSymbol", "ePort", "eSheetEntry", "eWire"):
        assert absent not in body


def test_the_connection_point_is_pin_only():
    """ConnectionX/ConnectionY read Orientation too.

    Added while fixing a different bug and carrying the same fault: a
    connection point is a pin idea, and the Try around the read cannot
    save a type that has no Orientation.
    """
    code = _decommented(_source())
    for prop in ("ConnectionX", "ConnectionY"):
        at = code.index(f"PropName = '{prop}'")
        window = code[at:at + 400]
        assert "ObjectId <> ePin" in window, (
            f"{prop} does not restrict itself to pins before reading "
            f"Orientation")


def test_the_net_highlight_path_uses_name_for_a_port():
    """It iterated ePort and read Obj.Text on everything but a sheet entry."""
    code = _decommented(_source())
    at = code.index("ObjNet :=")
    window = code[max(0, at - 600):at + 400]
    assert "SchObjectHasText" in window, (
        "the net-highlight path still decides between Name and Text by "
        "checking only for a sheet entry, so a Port takes the Text branch")


# ---------------------------------------------------------------------------
# Fault 1: the constant AD25 refuses.
# ---------------------------------------------------------------------------

def test_the_sentinel_is_not_the_32_bit_boundary():
    """AD25 rejects 2147483647 outright with "Invalid constant"."""
    code = _decommented(MAIN.read_text(encoding="utf-8", errors="replace"))
    assert "2147483647" not in code, (
        "the 32-bit boundary literal is back. AD25 refuses it while "
        "compiling and the loop never starts")

    m = re.search(r"MAX_INT\s*=\s*(\d+)\s*;", code)
    assert m, "MAX_INT is gone; DelphiScript does not predefine MaxInt"
    value = int(m.group(1))
    assert value < 2147483647
    # It is a "larger than anything real" sentinel for internal units,
    # where 1 unit is 1/10000 mil. It has to clear a realistic board.
    assert value >= 1000000000, (
        f"MAX_INT is {value}, which is under 100 inches in internal units "
        f"and could be reached by a real coordinate")


def test_no_hardcoded_boundary_literals_elsewhere():
    """Two sentinels bypassed the constant and carried the literal."""
    offenders = []
    for path in (GENERIC.parent).glob("*.pas"):
        if path.name == "Altium_MCP.pas":
            continue
        code = _decommented(path.read_text(encoding="utf-8", errors="replace"))
        for i, line in enumerate(code.splitlines(), 1):
            if "2147483647" in line:
                offenders.append(f"{path.name}:{i}")
    assert not offenders, (
        f"32-bit boundary literals outside the constant: {offenders}")

# AD21 property failures: inspect the real dispatcher, not a copied table.
def _routine(code: str, name: str) -> str:
    start = re.search(rf"(?mi)^(?:Function|Procedure) {name}\b", code)
    assert start, f"missing routine {name}"
    end = re.search(r"(?m)^End;", code[start.start():])
    assert end, f"missing end of {name}"
    body = code[start.start():start.start() + end.end()]
    # Keep quoted JSON/string literals intact while stripping Pascal comments.
    return re.sub(r"'(?:(?:'')|[^'])*'|\{[^}]*\}|//[^\n]*",
                  lambda m: m[0] if m[0].startswith("'") else " ",
                  body, flags=re.S)


def _assert_property_contract(code: str, prop: str, guard: str, rejected: str,
                              allowed: tuple = ()):
    capability = _routine(code, guard)
    if allowed:
        # An allowlist: the types that declare it are named, and the one
        # that stopped the bridge is not.
        for kind in allowed:
            assert re.search(rf"Obj\.ObjectId\s*=\s*{kind}\b", capability)
        assert not re.search(rf"\b{rejected}\b", capability)
    else:
        assert re.search(rf"Obj\.ObjectId\s*(?:=|<>)\s*{rejected}\b", capability)
    assert "Result := False" in capability
    for routine, diagnostic in (("GetSchPropertyGated", "unreadable"),
                                ("SetSchProperty", "unknown")):
        body = _routine(code, routine)
        start = re.search(rf"Else If PropName = '{prop}'\s+Then", body)
        assert start, f"missing {routine} {prop} dispatch"
        tail = body[start.end():]
        branch = re.split(r"\bElse If PropName\b", tail, maxsplit=1)[0]
        assert f"If {guard}(Obj) Then" in branch
        assert branch.index(guard) < branch.index(f"Obj.{prop}")
        if routine == "GetSchPropertyGated":
            assert f"NotePropertyDiag('{diagnostic}', PropName)" in branch
            assert "Result := ''" in body[:start.start()]
        else:
            assert "Matched := False" in branch
            assert "If Not Matched Then Result := 0" in body
            assert "If Result = 0 Then NotePropertyDiag('unknown', PropName)" in body


_UNSUPPORTED = [
    ("Text", "SchObjectHasText", "eParameterSet", ()),
    ("Text", "SchObjectHasText", "eWire", ()),
    ("IsHidden", "SchObjectHasIsHidden", "eNetLabel", ("ePin", "eParameter")),
    ("IsHidden", "SchObjectHasIsHidden", "eWire", ("ePin", "eParameter")),
]


@pytest.mark.parametrize("prop,guard,rejected,allowed", _UNSUPPORTED)
def test_ad21_unsupported_property_contract(prop, guard, rejected, allowed):
    _assert_property_contract(_source(), prop, guard, rejected, allowed)


@pytest.mark.parametrize("prop,guard,rejected,allowed", _UNSUPPORTED)
def test_property_regression_detects_removed_guards(prop, guard, rejected, allowed):
    """Mutate only an in-memory copy; each original crash must be detected."""
    source = _source()
    _assert_property_contract(source, prop, guard, rejected, allowed)
    for routine in ("GetSchPropertyGated", "SetSchProperty"):
        original = _routine(source, routine)
        broken = original.replace(f"If {guard}(Obj) Then", "If True Then")
        assert broken != original
        # _routine strips comments, so substitute by original routine offsets.
        start = source.index(f"Function {routine}(")
        end = source.index("\nEnd;", start) + len("\nEnd;")
        mutant = source[:start] + broken + source[end:]
        with pytest.raises(AssertionError):
            _assert_property_contract(mutant, prop, guard, rejected, allowed)
    if allowed:
        # Admitting the type that stopped the bridge, inside the guard only.
        start = source.index(f"Function {guard}(")
        end = source.index("\nEnd;", start)
        first = f"(Obj.ObjectId = {allowed[0]})"
        region = source[start:end].replace(
            first, f"{first} Or (Obj.ObjectId = {rejected})", 1)
        mutant = source[:start] + region + source[end:]
    else:
        mutant = re.sub(rf"(Obj\.ObjectId\s*(?:=|<>)\s*){rejected}\b", r"\1eDummy", source)
    assert mutant != source
    with pytest.raises(AssertionError):
        _assert_property_contract(mutant, prop, guard, rejected, allowed)


@pytest.mark.parametrize("name", ["Gen_CreateObject", "Gen_BatchCreate"])
def test_create_preflights_before_writing_or_registering(name):
    body = _routine(_source(), name)
    preflight = body.index("UnsupportedSchProperty(NewObj, PropsStr)")
    apply = body.index("ApplySetProperties(NewObj, PropsStr)")
    assert preflight < apply
    rejection = body[preflight:apply]
    assert "SchServer.DestroySchObject(NewObj)" in rejection
    assert "UNSUPPORTED_PROPERTY" in rejection
    assert "ResetPropertyDiag(0)" in body[:preflight]
    for registration in ("AddLibSymbolPrim(SchLib, Component, NewObj)",
                         "RegisterSchObjectInContainer(NewObj)"):
        assert apply < body.index(registration)
    if name == "Gen_CreateObject":
        assert "BuildErrorResponse" in rejection and "Exit;" in rejection
    else:
        # Failure must fall through to item reporting and the next iteration.
        assert "Inc(Failed)" in rejection
        assert "Exit;" not in rejection and "Break;" not in rejection
        assert "Else" in rejection
        loop = body.index("While True Do")
        assert loop < body.index("ResetPropertyDiag(0)", loop) < preflight
        assert '"property"' in body and '"object_type"' in body
        assert "Inc(Created)" in body[apply:]


def test_extracted_pascal_capabilities_and_creation_preflight(tmp_path):
    """Execute production guards/parser with FPC; this is not an Altium test."""
    import shutil
    import subprocess

    fpc = shutil.which("fpc")
    if not fpc:
        pytest.skip("Free Pascal Compiler (fpc) is not installed or not on PATH")
    source = _source()
    routines = "\n".join(_routine(source, name) for name in
                         ("SchObjectHasText", "SchObjectHasIsHidden", "SchObjectHasTextColor",
                          "SchObjectHasFontId", "SchObjectHasTextFontId",
                          "SchExtraOwner", "SchExtraFits", "SchShapeOwner",
                          "SchMemberGate", "UnsupportedSchProperty"))
    # Match all identifiers used by the real guards, so existing denylist
    # exclusions remain part of the executable test.
    types = sorted(set(re.findall(r"\be[A-Z]\w*", routines)) |
                   {"eNetLabel", "eParameterSet", "eParameter", "ePowerObject", "ePort", "eSheetEntry",
                    "eWire", "ePin", "eLabel", "eRectangle"})
    constants = "\n".join(f"  {name} = {i};" for i, name in enumerate(types))
    checks = [
        ("ePowerObject", "TextColor=128", "TextColor"),
        ("ePowerObject", "Location.X=10|Color=128|TextColor=0", "TextColor"),
        ("ePowerObject", "Color=128", ""),
        ("ePort", "TextColor=128", ""),
        ("eSheetEntry", "TextColor=128", ""),
        ("eHarnessEntry", "TextColor=128", ""),
        ("eParameterSet", "Text=bad", "Text"),
        ("eParameterSet", "Location.X=10|Text=bad|Location.Y=20", "Text"),
        ("eParameterSet", "Location.X=10|Location.Y=20", ""),
        ("eNetLabel", "Text=GOOD|IsHidden=true", "IsHidden"),
        ("eNetLabel", "IsHidden=false|Text=GOOD", "IsHidden"),
        ("eNetLabel", "Text=GOOD|Location.X=10|Location.Y=20", ""),
        ("eParameter", "Text=GOOD|IsHidden=true", ""),
        ("ePort", "Text=bad", "Text"),
        ("eSheetEntry", "Text=bad", "Text"),
        ("eWire", "IsHidden=true", "IsHidden"),
        ("eWire", "Text=bad", "Text"),
        ("ePin", "IsHidden=true", ""),
        ("eLabel", "Text=GOOD", ""),
        ("eNetLabel", "IsHidden|Text=GOOD", ""),
        ("eNetLabel", "Text=contains=equals", ""),
        ("eNetLabel", "", ""),
        ("ePin", "Symbol_Outer=1|DefinedFunctions=A;B", ""),
        ("eWire", "Symbol_Outer=1", "Symbol_Outer"),
        ("ePin", "PinsMoveable=true", "PinsMoveable"),
        ("eSchComponent", "ShowHiddenPins=true", ""),
        ("eArc", "Radius=50|StartAngle=10|EndAngle=90", ""),
        ("eEllipse", "Radius=50|SecondaryRadius=20", ""),
        ("eEllipse", "Radius=50|StartAngle=10", "StartAngle"),
        ("eRectangle", "Location.X=10|Radius=5", "Radius"),
        ("ePolyline", "EndLineShape=Arrow|LineShapeSize=1", ""),
        ("eArc", "EmbedImage=true", "EmbedImage"),
    ]
    calls = "\n".join(
        f"  Obj.ObjectId := {kind}; if UnsupportedSchProperty(Obj, '{props}') <> '{expected}' then Halt({i});"
        for i, (kind, props, expected) in enumerate(checks, 1))
    program = ("program property_preflight;\n{$mode delphi}\nuses SysUtils;\nconst\n" + constants +
               "\ntype ISch_GraphicalObject = class\n  ObjectId: Integer;\nend;\n" + routines +
               "\nvar Obj: ISch_GraphicalObject;\nbegin\n  Obj := ISch_GraphicalObject.Create;\n" +
               calls + "\n  Obj.Free;\nend.\n")
    path = tmp_path / "property_preflight.pas"
    path.write_text(program, encoding="utf-8")
    compiled = subprocess.run([fpc, str(path)], cwd=tmp_path, capture_output=True, text=True)
    assert compiled.returncode == 0, compiled.stdout + compiled.stderr
    executable = tmp_path / ("property_preflight.exe" if os.name == "nt" else "property_preflight")
    result = subprocess.run([str(executable)], capture_output=True, text=True)
    assert result.returncode == 0, f"production preflight failed case {result.returncode}: {result.stderr}"


def test_extracted_pascal_single_and_mixed_batch_creation(tmp_path):
    """Execute actual creation routines against observable Altium API stubs.

    Transport JSON decoding and API objects are mocked; the preflight,
    destruction, registration, counters and batch JSON assembly are production
    Pascal. No claim about the real Altium scripting engine is made here.
    """
    import json
    import shutil
    import subprocess

    fpc = shutil.which("fpc")
    if not fpc:
        pytest.skip("Free Pascal Compiler (fpc) is not installed or not on PATH")
    source = _source()
    main = MAIN.read_text(encoding="utf-8")
    guards = "\n".join(_routine(source, name) for name in
                       ("SchObjectHasText", "SchObjectHasIsHidden", "SchObjectHasTextColor",
                        "SchObjectHasFontId", "SchObjectHasTextFontId",
                        "SchExtraOwner", "SchExtraFits", "SchShapeOwner",
                        "SchMemberGate", "UnsupportedSchProperty"))
    creators = "\n".join(_routine(source, name) for name in
                         ("Gen_CreateObject", "Gen_BatchCreate"))
    parsers = "\n".join(_routine(main, name) for name in ("NextBatchOp", "GetBatchField", "GetBatchTail"))
    # The real edit helpers the creators open and close their edit with.
    parsers += ("\nvar SchEditOpen, SchHeldPath: String; SchBulkHold, SchHeld: Boolean;"
                "\n    SchHeldDoc: TSchObject;\n"
                + "\n".join(_routine(main, name) for name in (
                    "SchDocPath", "SchReleaseHeld", "SchPopEdit",
                    "SchBeginEdit", "SchEndEdit")))
    stubs = r'''
program creation_regression;
{$mode delphi}
uses SysUtils;
const @@TYPES@@ eCreate_Default=0;
type
  TSchObject = class
    ObjectId: Integer;
    DocumentName: String;
    CurrentSchComponent: TSchObject;
    Registered: Boolean;
    procedure AddSchObject(Obj: TSchObject);
    procedure RegisterSchObjectInContainer(Obj: TSchObject);
    procedure GraphicallyInvalidate;
  end;
  ISch_GraphicalObject = TSchObject;
  ISch_Document = TSchObject;
  ISch_Lib = TSchObject;
  ISch_Component = TSchObject;
  TProcessControl = class
    procedure PreProcess(Doc: TSchObject; Context: String);
    procedure PostProcess(Doc: TSchObject; Context: String);
  end;
  TSchServer = class
    ProcessControl: TProcessControl;
    Doc: TSchObject;
    function SchObjectFactory(Kind, Mode: Integer): TSchObject;
    procedure DestroySchObject(Obj: TSchObject);
    function GetCurrentSchDocument: TSchObject;
  end;
var SchServer: TSchServer;
    RegisteredCount, DestroyedCount, AppliedCount, ResetCount: Integer;
    DiagDirty: Boolean;
procedure TSchObject.AddSchObject(Obj: TSchObject);
begin
  if Obj.Registered then Halt(51);
  Obj.Registered := True;
  Inc(RegisteredCount);
end;
procedure TSchObject.RegisterSchObjectInContainer(Obj: TSchObject);
begin AddSchObject(Obj); end;
procedure TSchObject.GraphicallyInvalidate;
begin end;
procedure TProcessControl.PreProcess(Doc: TSchObject; Context: String);
begin end;
procedure TProcessControl.PostProcess(Doc: TSchObject; Context: String);
begin end;
function TSchServer.SchObjectFactory(Kind, Mode: Integer): TSchObject;
begin
  if DiagDirty then Halt(52);
  Result := TSchObject.Create;
  Result.ObjectId := Kind;
end;
procedure TSchServer.DestroySchObject(Obj: TSchObject);
begin
  if Obj.Registered then Halt(53);
  Inc(DestroyedCount);
  DiagDirty := True;
  Obj.Free;
end;
function TSchServer.GetCurrentSchDocument: TSchObject;
begin Result := Doc; end;
procedure ResetPropertyDiag(Dummy: Integer);
begin DiagDirty := False; Inc(ResetCount); end;
procedure SchRegisterObject(Container, Obj: TSchObject);
begin if not Obj.Registered then Halt(54); end;
procedure ApplyNoErcDefaults(Obj: TSchObject);
begin end;
procedure MarkDocDirtyByPath(Path: String);
begin end;
var LibAdds, OwnerSets: Integer;
procedure SetOwnerPart(Obj, Component: TSchObject);
begin Inc(OwnerSets); end;
function AddLibSymbolPrim(SchLib, Component, Obj: TSchObject): Boolean;
begin Inc(LibAdds); SchLib.RegisterSchObjectInContainer(Obj); Result := True; end;
procedure MarkLibDirty(SchLib: TSchObject);
begin end;
function RenderPropertyDiagJson(Dummy: Integer): String;
begin
  Result := '{"unknown_count":0,"unknown":[],"failed_count":0,"failed":[],'
          + '"unreadable_count":0,"unreadable":[]}';
end;
function ObjectTypeFromString(S: String): Integer;
begin
  Result := -1;
  if S='eParameterSet' then Result:=eParameterSet;
  if S='eNetLabel' then Result:=eNetLabel;
  if S='eParameter' then Result:=eParameter;
  if S='ePowerObject' then Result:=ePowerObject;
end;
function UnknownObjectTypeMessage(S: String): String;
begin Result := S; end;
function SchOnlyTypeMessage(S: String; ToolName: String): String;
begin Result := S; end;
function EscapeJsonString(S: String): String;
begin Result := S; end;
function BuildErrorResponse(Id, Code, Message: String): String;
begin Result := '{"code":"'+Code+'","message":"'+Message+'"}'; end;
function BuildSuccessResponse(Id, Payload: String): String;
begin Result := Payload; end;
'''
    # Every type the guards name, so a longer list still compiles.
    kinds = sorted(set(re.findall(r"\be[A-Z]\w*", guards)) |
                   {"ePort", "eSheetEntry", "eParameterSet", "eNetLabel", "eParameter", "ePowerObject", "eSchLib"})
    stubs = stubs.replace("@@TYPES@@", " ".join(f"{k}={n};" for n, k in enumerate(kinds, 1)))
    transport = r'''
function ExtractJsonValue(Params, Key: String): String;
begin
  if Key='operations' then Result:=Params
  else Result:=GetBatchField(Params, Key);
end;
'''
    application = r'''
procedure ApplySetProperties(Obj: TSchObject; Props: String);
begin
  if UnsupportedSchProperty(Obj, Props)<>'' then Halt(55);
  if DiagDirty then Halt(56);
  Inc(AppliedCount);
  DiagDirty := True;
end;
'''
    execution = r'''
procedure PrintCounts;
begin
  WriteLn(RegisteredCount, ',', DestroyedCount, ',', AppliedCount, ',', ResetCount);
end;
begin
  SchServer := TSchServer.Create;
  SchServer.ProcessControl := TProcessControl.Create;
  SchServer.Doc := TSchObject.Create;
  DiagDirty := True;
  WriteLn(Gen_CreateObject('object_type=eNetLabel;properties=IsHidden=true', '1'));
  PrintCounts;
  WriteLn(Gen_CreateObject('object_type=eParameterSet;properties=Text=bad', '2'));
  PrintCounts;
  WriteLn(Gen_CreateObject('object_type=eNetLabel;properties=Text=GOOD', '3'));
  PrintCounts;
  RegisteredCount:=0; DestroyedCount:=0; AppliedCount:=0; ResetCount:=0;
  DiagDirty := True;
  WriteLn(Gen_BatchCreate(
    'object_type=eNetLabel;properties=IsHidden=true~~' +
    'object_type=eNetLabel;properties=Text=GOOD~~' +
    'object_type=eParameterSet;properties=Text=bad~~' +
    'object_type=eParameterSet;properties=Location.X=10|Location.Y=20', '4'));
  PrintCounts;
  WriteLn(Gen_CreateObject('object_type=eParameter;properties=IsHidden=true', '5'));
  PrintCounts;
  RegisteredCount:=0; DestroyedCount:=0; AppliedCount:=0; ResetCount:=0;
  WriteLn(Gen_CreateObject('object_type=ePowerObject;properties=Color=123|TextColor=128', '6'));
  PrintCounts;
  RegisteredCount:=0; DestroyedCount:=0; AppliedCount:=0; ResetCount:=0;
  WriteLn(Gen_BatchCreate(
    'object_type=ePowerObject;properties=TextColor=128~~' +
    'object_type=ePowerObject;properties=Text=GOOD|Color=123~~' +
    'object_type=ePowerObject;properties=Location.X=10|TextColor=128~~' +
    'object_type=eNetLabel;properties=Text=GOOD', '7'));
  PrintCounts;
  RegisteredCount:=0; DestroyedCount:=0; AppliedCount:=0; ResetCount:=0;
  WriteLn(Gen_BatchCreate(
    'scope=doc:C:\other.SchDoc;object_type=eNetLabel;properties=Text=GOOD~~' +
    'object_type=eNetLabel;properties=Text=GOOD', '8'));
  PrintCounts;
  RegisteredCount:=0; DestroyedCount:=0; AppliedCount:=0; ResetCount:=0;
  SchServer.Doc.ObjectId := eSchLib;
  SchServer.Doc.CurrentSchComponent := TSchObject.Create;
  WriteLn(Gen_CreateObject('object_type=eNetLabel;container=component;properties=Text=GOOD', '9'));
  PrintCounts;
  WriteLn(LibAdds, ',', OwnerSets);
  WriteLn(Gen_CreateObject('object_type=eNetLabel;container=component;properties=Text=GOOD|OwnerPartId=2', '10'));
  WriteLn(LibAdds, ',', OwnerSets);
end.
'''
    path = tmp_path / "creation_regression.pas"
    path.write_text(stubs + parsers + transport + guards + application + creators + execution,
                    encoding="utf-8")
    compiled = subprocess.run([fpc, str(path)], cwd=tmp_path, capture_output=True, text=True)
    assert compiled.returncode == 0, compiled.stdout + compiled.stderr
    executable = path.with_suffix(".exe" if os.name == "nt" else "")
    result = subprocess.run([str(executable)], capture_output=True, text=True)
    assert result.returncode == 0, f"mock API invariant failed ({result.returncode}): {result.stdout} {result.stderr}"
    lines = result.stdout.splitlines()
    assert json.loads(lines[0]) == {"code": "UNSUPPORTED_PROPERTY", "message": "Property IsHidden is not supported on eNetLabel"}
    assert lines[1] == "0,1,0,1"
    assert json.loads(lines[2]) == {"code": "UNSUPPORTED_PROPERTY", "message": "Property Text is not supported on eParameterSet"}
    assert lines[3] == "0,2,0,2"
    zero = {"unknown_count": 0, "unknown": [], "failed_count": 0, "failed": [],
            "unreadable_count": 0, "unreadable": []}
    assert json.loads(lines[4]) == {"created": True, "object_type": "eNetLabel",
                                    "properties": zero}
    assert lines[5] == "1,2,1,3"
    assert json.loads(lines[6]) == {
        "created": 2, "failed": 2, "total": 4,
        "failures": [
            {"index": 0, "object_type": "eNetLabel", "reason": "UNSUPPORTED_PROPERTY", "property": "IsHidden"},
            {"index": 2, "object_type": "eParameterSet", "reason": "UNSUPPORTED_PROPERTY", "property": "Text"},
        ],
        "property_problems": [],
    }
    assert lines[7] == "2,2,2,5"
    assert json.loads(lines[8]) == {"created": True, "object_type": "eParameter",
                                    "properties": zero}
    assert lines[9] == "3,2,3,6"
    assert json.loads(lines[10]) == {"code": "UNSUPPORTED_PROPERTY", "message": "Property TextColor is not supported on ePowerObject"}
    assert lines[11] == "0,1,0,1"
    assert json.loads(lines[12]) == {
        "created": 2, "failed": 2, "total": 4,
        "failures": [
            {"index": 0, "object_type": "ePowerObject", "reason": "UNSUPPORTED_PROPERTY", "property": "TextColor"},
            {"index": 2, "object_type": "ePowerObject", "reason": "UNSUPPORTED_PROPERTY", "property": "TextColor"},
        ],
        "property_problems": [],
    }
    assert lines[13] == "2,2,2,5"
    # A scope naming another document is refused before anything is made.
    assert json.loads(lines[14]) == {
        "created": 1, "failed": 1, "total": 2,
        "failures": [{"index": 0, "object_type": "eNetLabel", "reason": "SCOPE_NOT_SUPPORTED"}],
        "property_problems": [],
    }
    assert lines[15] == "1,0,1,3"
    # container=component goes through the library, with the part set
    # unless OwnerPartId was given.
    assert json.loads(lines[16]) == {"created": True, "object_type": "eNetLabel",
                                     "properties": zero}
    assert lines[17] == "1,0,1,1"
    assert lines[18] == "1,1"
    assert json.loads(lines[19])["created"] is True
    assert lines[20] == "2,1"
