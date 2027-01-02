# SPDX-License-Identifier: Apache-2.0
# Copyright (c) 2026 George Saliba <george.saliba@salitronic.com>
"""A forced compile saves only its own project's edited sheets.

force_recompile (on the net and connectivity reads) and proj_force_recompile
save the target project's schematic sheets and harness files that are
modified or were edited, then compile. They never write another project, a
free document, the project's board or libraries, or its project file, and
they do not open any file to decide what to save. A save that writes
nothing is reported as a failed write.

The save routines are compiled with Free Pascal as they are in Main.pas,
against stand-in documents whose save writes a real file; the file times
are what the routines read, as in Altium.
"""
from __future__ import annotations

import asyncio
import re
import shutil
import subprocess
from pathlib import Path

import pytest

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


def _whole(unit: str, name: str) -> str:
    text = _text(unit)
    start = re.search(rf"(?m)^(?:Function|Procedure) {name}\b", text)
    assert start, name
    end = re.search(r"(?m)^End;", text[start.start():])
    return text[start.start():start.start() + end.end()]


# ---------------------------------------------------------------------------
# Behaviour, compiled
# ---------------------------------------------------------------------------

_STANDINS = r"""
type
  TServerDoc = class
    Path : String;
    Modified : Boolean;
    Fails : Boolean;       { raises, writes nothing, clears Modified (as Altium) }
    KeepsAge : Boolean;    { written in the step it was last written in }
    InitAge : LongInt;
    procedure SetModified(B : Boolean);
    procedure DoFileSave(Kind : String);
  end;
  IServerDocument = TServerDoc;
  TDocRef = class
    FPath : String;
    property DM_FullPath : String read FPath;
  end;
  IDocument = TDocRef;
  TProj = class
    Docs : TList;
    function DM_LogicalDocumentCount : Integer;
    function DM_LogicalDocuments(I : Integer) : TDocRef;
  end;
  IProject = TProj;
  TClient = class
    Open : TStringList;
    function GetDocumentByPath(P : String) : TServerDoc;
  end;

var
  SavePassSeen, SkippedLibNames, SaveScope, HeldFiles, WritesFailedAt, ReadOnlyFiles : String;
  LibsSkippedClean, CleanLeftAlone, SaveAttempts, SavesHeld, WritesFailed, ReadOnlyUnsaved : Integer;
  SavingOff : Boolean;
  Client : TClient;
  Edited : TStringList;
  OldAge : LongInt;

procedure TServerDoc.SetModified(B : Boolean);
begin
  Modified := B;
end;

procedure TServerDoc.DoFileSave(Kind : String);
var F : TextFile;
begin
  if Fails then
  begin
    Modified := False;
    raise Exception.Create('read-only');
  end;
  AssignFile(F, Path); Rewrite(F); WriteLn(F, 'saved'); CloseFile(F);
  if KeepsAge then FileSetDate(Path, InitAge);
  Modified := False;
end;

function TProj.DM_LogicalDocumentCount : Integer;
begin
  Result := Docs.Count;
end;

function TProj.DM_LogicalDocuments(I : Integer) : TDocRef;
begin
  Result := TDocRef(Docs[I]);
end;

function TClient.GetDocumentByPath(P : String) : TServerDoc;
var I : Integer;
begin
  Result := nil;
  I := Open.IndexOf(UpperCase(P));
  if I >= 0 then Result := TServerDoc(Open.Objects[I]);
end;

function IsLibraryDocPath(FilePath : String) : Boolean;
var E : String;
begin
  E := UpperCase(ExtractFileExt(FilePath));
  Result := (E = '.SCHLIB') or (E = '.PCBLIB');
end;

function DocWasEdited(FilePath : String) : Boolean;
begin
  Result := Edited.IndexOf(UpperCase(FilePath)) >= 0;
end;

procedure ForgetDocEdited(FilePath : String);
var I : Integer;
begin
  I := Edited.IndexOf(UpperCase(FilePath));
  if I >= 0 then Edited.Delete(I);
end;

procedure EdForget(Path : String; Op : String);
begin
end;
"""

_DRIVER = r"""
var
  Dir : String;
  A, B : TProj;

function Doc(P : TProj; Name : String; IsOpen, IsModified : Boolean) : TServerDoc;
var F : TextFile; R : TDocRef;
begin
  R := TDocRef.Create; R.FPath := Dir + Name; P.Docs.Add(R);
  AssignFile(F, R.FPath); Rewrite(F); WriteLn(F, 'old'); CloseFile(F);
  FileSetDate(R.FPath, OldAge);
  Result := nil;
  if not IsOpen then Exit;
  Result := TServerDoc.Create;
  Result.Path := R.FPath; Result.Modified := IsModified;
  Result.InitAge := OldAge;
  Client.Open.AddObject(UpperCase(R.FPath), Result);
end;

procedure Report(Tag : String);
var I : Integer; Names : String;
begin
  Names := '';
  for I := 0 to Client.Open.Count - 1 do
    if FileAge(TServerDoc(Client.Open.Objects[I]).Path)
       <> TServerDoc(Client.Open.Objects[I]).InitAge then
      Names := Names + ExtractFileName(TServerDoc(Client.Open.Objects[I]).Path) + ',';
  WriteLn(Tag, ' written=', Names);
  WriteLn(Tag, ' attempts=', SaveAttempts, ' failed=', WritesFailed,
          ' at=', WritesFailedAt, ' held=', SavesHeld, ' heldfiles=', HeldFiles,
          ' scope=', SaveScope);
end;

procedure Reset;
begin
  SaveAttempts := 0; WritesFailed := 0; WritesFailedAt := '';
  SavesHeld := 0; HeldFiles := '';
end;

begin
  Dir := ParamStr(1);
  OldAge := DateTimeToFileDate(Now - 1);
  Client := TClient.Create; Client.Open := TStringList.Create;
  Edited := TStringList.Create;
  A := TProj.Create; A.Docs := TList.Create;
  B := TProj.Create; B.Docs := TList.Create;
  SaveScope := 'everything';
  SavingOff := False;

  Doc(A, 'A1.SchDoc', True, True);
  Doc(A, 'A2.SchDoc', True, False);
  Doc(A, 'A.PcbDoc', True, True);
  Doc(A, 'AH.Harness', True, False);
  Edited.Add(UpperCase(Dir + 'AH.Harness'));
  Doc(A, 'A3.SchDoc', True, True).Fails := True;
  with Doc(A, 'A4.SchDoc', True, True) do
  begin
    KeepsAge := True;
    { A file time moves in 2 s steps: start at a new one, so that the save }
    { below falls in the same step as the stamp.                           }
    InitAge := DateTimeToFileDate(Now);
    while DateTimeToFileDate(Now) = InitAge do Sleep(5);
    InitAge := DateTimeToFileDate(Now);
    FileSetDate(Path, InitAge);
  end;
  Doc(A, 'Closed.SchDoc', False, False);
  Doc(B, 'B1.SchDoc', True, True);

  Reset;
  SaveProjectSheets(A);
  Report('A');

  { Saving switched off: nothing written, the edited sheet held back. }
  SavingOff := True;
  TServerDoc(Client.Open.Objects[Client.Open.IndexOf(UpperCase(Dir + 'A2.SchDoc'))]).Modified := True;
  Reset;
  SaveProjectSheets(A);
  Report('OFF');
end.
"""


def _run_save_pass(tmp_path: Path) -> dict[str, dict[str, str]]:
    fpc = shutil.which("fpc")
    if not fpc:
        pytest.skip("Free Pascal Compiler (fpc) is not installed or not on PATH")
    routines = [_whole("Main.pas", n) for n in (
        "NoteWriteFailed", "SaveHeldBack", "ReadOnlyHeld", "SaveOneDocByDocRef", "SaveProjectSheets")]
    # DelphiScript builds a set with MkSet; Free Pascal writes it literally.
    routines = [r.replace("MkSet(rfReplaceAll)", "[rfReplaceAll]") for r in routines]
    program = "\n".join(["program saves;", "{$mode delphi}{$H+}",
                         "uses SysUtils, Classes;", _STANDINS, *routines, _DRIVER])
    build = tmp_path / "build"
    build.mkdir()
    src = build / "saves.pas"
    src.write_text(program, encoding="utf-8")
    built = subprocess.run([fpc, "-v0", f"-FE{build}", str(src)],
                           capture_output=True, text=True)
    assert built.returncode == 0, built.stdout + built.stderr
    docs = tmp_path / "docs"
    docs.mkdir()
    ran = subprocess.run([str(build / "saves.exe"), str(docs) + "\\"],
                         capture_output=True, text=True, timeout=60)
    assert ran.returncode == 0, ran.stdout + ran.stderr
    out: dict[str, dict[str, str]] = {}
    for line in ran.stdout.splitlines():
        tag, _, rest = line.partition(" ")
        for key, value in re.findall(r"(\w+)=(\S*)", rest):
            out.setdefault(tag, {})[key] = value
    return out


@pytest.fixture(scope="module")
def save_pass(tmp_path_factory):
    return _run_save_pass(tmp_path_factory.mktemp("save_pass"))


def test_only_the_projects_edited_sheets_are_written(save_pass):
    written = set(filter(None, save_pass["A"]["written"].split(",")))
    # A1 modified, AH edited by a tool. A4 is written too, inside the file
    # time's step, so its age cannot show it (and it is no failure, below).
    assert written == {"A1.SchDoc", "AH.Harness"}
    # Never the clean sheet, the board, the other project or a closed sheet.
    assert not written & {"A2.SchDoc", "A.PcbDoc", "B1.SchDoc", "Closed.SchDoc"}


def test_a_save_that_writes_nothing_is_reported(save_pass):
    a = save_pass["A"]
    # A1, AH, A3 and A4 reached the save; only A3 raised.
    assert a["attempts"] == "4"
    assert a["failed"] == "1"
    assert a["at"] == '"save:A3.SchDoc"'


def test_the_scope_is_put_back(save_pass):
    assert save_pass["A"]["scope"] == "everything"
    assert save_pass["OFF"]["scope"] == "everything"


def test_saving_off_writes_nothing_and_names_what_it_held(save_pass):
    off = save_pass["OFF"]
    assert off["written"] == save_pass["A"]["written"]
    # A2, newly modified, is held; nothing is a failure. (A3's failed save
    # cleared its Modified, as Altium does, and no tool edited it.)
    assert off["held"] == "1" and off["failed"] == "0"
    assert off["heldfiles"] == "A2.SchDoc"


# ---------------------------------------------------------------------------
# Wiring
# ---------------------------------------------------------------------------

def test_the_sheet_pass_opens_no_file_and_walks_no_other_project():
    body = _routine("Main.pas", "Procedure SaveProjectSheets(Project : IProject);")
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
