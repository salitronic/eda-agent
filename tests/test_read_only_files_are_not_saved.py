# SPDX-License-Identifier: Apache-2.0
# Copyright (c) 2026 George Saliba <george.saliba@salitronic.com>
"""A file marked read-only on disk is never sent to a save.

Altium answers such a save with an "Access to the path ... is denied" box
that stops the bridge, then clears the document's modified flag, so its
edits read as saved. Each save of an open document asks ReadOnlyHeld
first, and the reply names what was not written.

The routines are compiled with Free Pascal as they are in the scripts.
"""
from __future__ import annotations

import json
import re
import shutil
import stat
import subprocess
from pathlib import Path

import pytest

from tests.pascal_source import functions, strip_comments
from tests.test_force_recompile_saves_one_project import _STANDINS, _whole

_SCRIPTS = Path(__file__).resolve().parents[1] / "scripts" / "altium"

_DRIVER = r"""
var
  Dir : String;

procedure Visit(Name : String; IsModified : Boolean);
var S : TServerDoc; R : TDocRef; Before : LongInt;
begin
  R := TDocRef.Create; R.FPath := Dir + Name;
  S := TServerDoc.Create; S.Path := R.FPath; S.Modified := IsModified;
  Client.Open.AddObject(UpperCase(R.FPath), S);
  Before := SaveAttempts;
  SaveOneDocByDocRef(R);
  WriteLn(Name, '|', SaveAttempts - Before, '|', S.Modified);
end;

begin
  Dir := ParamStr(1);
  Client := TClient.Create; Client.Open := TStringList.Create;
  Edited := TStringList.Create;
  Edited.Add(UpperCase(Dir + 'LockedTool.SchDoc'));
  WriteLn(ReadOnlyNote('{"success":true,"data":{"a":1}}'));
  Visit('Open.SchDoc', True);
  Visit('LockedEdited.SchDoc', True);
  Visit('LockedTool.SchDoc', False);
  Visit('LockedClean.SchDoc', False);
  WriteLn(ReadOnlyHeld(Dir + 'LockedEdited.SchDoc', True), ReadOnlyHeld(Dir + 'None.SchDoc', True));
  WriteLn(ReadOnlyUnsaved, ' ', WritesFailed, ' ', WritesFailedAt);
  WriteLn(ReadOnlyNote('{"success":true,"data":{"a":1}}'));
  WriteLn(ReadOnlyNote('{"success":true,"data":{}}'));
  WriteLn(ReadOnlyNote('{"success":false}'));
end.
"""

_PATHS_JSON = r"""
function PipePathsToJsonArray(PathList : String) : String;
begin
  Result := '["' + StringReplace(StringReplace(PathList, '\', '\\', [rfReplaceAll]),
                                 '|', '","', [rfReplaceAll]) + '"]';
end;
"""


@pytest.fixture(scope="module")
def pass_output(tmp_path_factory):
    fpc = shutil.which("fpc")
    if not fpc:
        pytest.skip("Free Pascal Compiler (fpc) is not installed or not on PATH")
    tmp = tmp_path_factory.mktemp("read_only")
    docs = tmp / "docs"
    docs.mkdir()
    locked = [docs / f"{n}.SchDoc" for n in ("LockedEdited", "LockedTool", "LockedClean")]
    for path in [docs / "Open.SchDoc", *locked]:
        path.write_text("old")
    for path in locked:
        path.chmod(stat.S_IREAD)
    routines = [_whole("Main.pas", n).replace("MkSet(rfReplaceAll)", "[rfReplaceAll]")
                for n in ("NoteWriteFailed", "SaveHeldBack", "ReadOnlyHeld",
                          "SaveOneDocByDocRef")]
    src = tmp / "ro.pas"
    src.write_text("\n".join([
        "program ro;", "{$mode delphi}{$H+}", "uses SysUtils, Classes;", _STANDINS,
        *routines, _PATHS_JSON, _whole("StatusForm.pas", "ReadOnlyNote"), _DRIVER]),
        encoding="utf-8")
    built = subprocess.run([fpc, "-v0", f"-FE{tmp}", str(src)], capture_output=True, text=True)
    assert built.returncode == 0, built.stdout + built.stderr
    try:
        ran = subprocess.run([str(next(p for p in (tmp / "ro.exe", tmp / "ro") if p.exists())),
                              str(docs) + "\\"], capture_output=True, text=True, timeout=60)
        assert ran.returncode == 0, ran.stdout + ran.stderr
        text = [p.read_text() for p in locked]
    finally:
        for path in locked:
            path.chmod(stat.S_IREAD | stat.S_IWRITE)
    return ran.stdout.splitlines(), text


def test_only_the_writable_sheet_reaches_the_save(pass_output):
    out, locked = pass_output
    assert out[1:5] == ["Open.SchDoc|1|FALSE",
                        "LockedEdited.SchDoc|0|TRUE",     # the flag is kept
                        "LockedTool.SchDoc|0|FALSE",
                        "LockedClean.SchDoc|0|FALSE"]
    assert locked == ["old"] * 3


def test_edits_left_in_altium_are_counted_once_and_fail_the_write(pass_output):
    out, _ = pass_output
    assert out[5] == "TRUEFALSE"                          # asked again; no such file
    assert out[6] == '2 2 "save:LockedEdited.SchDoc","save:LockedTool.SchDoc"'


def test_the_reply_names_each_file(pass_output):
    out, _ = pass_output
    assert out[0] == '{"success":true,"data":{"a":1}}'    # nothing held, nothing added
    for line in out[7:9]:
        data = json.loads(line)["data"]
        assert [Path(p).name for p in data["read_only_not_saved"]] == [
            "LockedEdited.SchDoc", "LockedTool.SchDoc", "LockedClean.SchDoc"]
        assert data["read_only_unsaved"] == 2
    assert out[9] == '{"success":false}'


def _code(unit: str) -> dict[str, str]:
    return functions(strip_comments((_SCRIPTS / unit).read_text(
        encoding="utf-8", errors="replace")))


@pytest.mark.parametrize("unit,name", [
    ("Main.pas", "SaveOneDocByDocRef"), ("Main.pas", "SaveProjectFile"),
    ("Main.pas", "SaveProjectMembers"), ("Application.pas", "App_SaveDocument"),
    ("Library.pas", "RefreshSchLibFromDisk"), ("Generic.pas", "Gen_SimCfgDocument"),
])
def test_a_save_in_place_asks_before_it_touches_the_document(unit, name):
    body = _code(unit)[name]
    assert body.index("ReadOnlyHeld(") < body.index("SetModified(True)")
    assert body.index("ReadOnlyHeld(") < body.index("DoFileSave(")


def test_the_outjob_and_drawing_saves_ask_too():
    bodies = [b for b in _code("Project.pas").values()
              if "SaveHeldBack(Path)" in b and "DoFileSave(" in b]
    assert len(bodies) == 2
    for body in bodies:
        assert body.index("ReadOnlyHeld(Path, True)") < body.index("DoFileSave(")


def test_a_saving_close_stops_before_closing_over_unsaved_edits():
    body = _code("Project.pas")["Proj_Close"]
    assert (body.index("SaveProjectFile(Project)") < body.index("If ReadOnlyUnsaved > 0 Then")
            < body.index("WorkspaceManager:CloseObject"))


def test_save_all_is_not_saved_while_a_read_only_file_holds_edits():
    body = _code("Application.pas")["App_SaveAll"]
    assert "(SaveAttempts = 0) And (ReadOnlyUnsaved > 0)" in body
    assert re.search(r'"saved":\' \+ BoolToJsonStr\(ReadOnlyUnsaved = 0\)', body)


def test_the_list_is_cleared_for_each_command_and_put_on_the_reply():
    form = _code("StatusForm.pas")
    assert "ReadOnlyFiles := '';" in form["ResetItemState"]
    assert "ReadOnlyUnsaved := 0;" in form["ResetItemState"]
    assert "ReadOnlyNote(Result)" in form["ProcessOne"]
