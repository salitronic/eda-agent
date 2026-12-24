# SPDX-License-Identifier: Apache-2.0
# Copyright (c) 2026 George Saliba <george.saliba@salitronic.com>
"""A request file that cannot be deleted is still run only once.

Another program (a virus scanner, a sync client) can hold a request file
open so that DeleteFile fails without raising. The loop remembers the id,
passes the file over, and keeps the list on disk for the loop after a
restart. The client reads the same list.
"""
from __future__ import annotations

import os
import re
import shutil
import subprocess
from pathlib import Path

import pytest

from eda_agent.bridge import AltiumBridge
from eda_agent.bridge.exceptions import AltiumTimeoutError
from eda_agent.bridge.script_crash import TAKEN_FILE, halted_request, left_undeleted
from tests.pascal_source import strip_comments

SCRIPTS = Path(__file__).resolve().parents[1] / "scripts" / "altium"
RID = "9c4a5a95-00000001-kabcd1234"


def _routine(code: str, name: str) -> str:
    start = re.search(rf"(?mi)^(?:Function|Procedure) {name}\b", code)
    assert start, name
    end = re.search(r"(?m)^End;", code[start.start():])
    return code[start.start():start.start() + end.end()]


def test_the_loop_takes_every_request_the_same_way():
    status = strip_comments((SCRIPTS / "StatusForm.pas").read_text(encoding="utf-8"))
    main = strip_comments((SCRIPTS / "Main.pas").read_text(encoding="utf-8"))
    assert "TakeRequestFile(RequestPath, RequestId)" in _routine(status, "ProcessSingleRequest")
    assert "DeleteFile(RequestPath)" not in status
    assert "IsStuckRequest(" in _routine(main, "ScanForRequestFile")
    assert "TakeRequestFile(" in _routine(main, "CleanupOrphanRequests")


def test_the_list_as_the_script_keeps_it(tmp_path):
    fpc = shutil.which("fpc")
    if not fpc:
        pytest.skip("Free Pascal Compiler (fpc) is not installed or not on PATH")
    main = (SCRIPTS / "Main.pas").read_text(encoding="utf-8")
    routines = "\n".join(_routine(main, n) for n in (
        "StuckRequestsPath", "IsStuckRequest", "SaveStuckRequests",
        "TakeRequestFile", "RetryStuckRequest")).replace("MkSet(rfReplaceAll)", "[rfReplaceAll]")
    (tmp_path / "t.pas").write_text("""program t;
{$mode delphi}
uses Classes, SysUtils;
var WorkspaceDir, StuckRequests, Held: String;
function DeleteFile(P: String): Boolean;
begin if P = Held then Result := False else Result := SysUtils.DeleteFile(P); end;
procedure WriteFileContent(P, S: String);
var L: TStringList;
begin L := TStringList.Create; L.Text := S; L.SaveToFile(P); L.Free; end;
procedure AppendLog(S: String); begin end;
function FormatLogStamp(D: Integer): String; begin Result := ''; end;
""" + routines + """
procedure Check(Ok: Boolean; Name: String);
begin if not Ok then begin WriteLn('FAIL ', Name); Halt(1); end; end;
begin
  WorkspaceDir := IncludeTrailingPathDelimiter(ParamStr(1));
  WriteFileContent(WorkspaceDir + 'a', 'x');
  WriteFileContent(WorkspaceDir + 'b', 'x');
  TakeRequestFile(WorkspaceDir + 'a', 'aa-1');
  Check(not IsStuckRequest('aa-1'), 'deleted is not stuck');
  Held := WorkspaceDir + 'b';
  TakeRequestFile(Held, 'bb-2');
  TakeRequestFile(Held, 'bb-2');
  Check(StuckRequests = '|BB-2|', 'one entry');
  Check(IsStuckRequest('bb-2') and not IsStuckRequest('b-2'), 'whole ids');
  Check(FileExists(StuckRequestsPath(0)), 'kept on disk');
  RetryStuckRequest(Held, 'bb-2');
  Check(IsStuckRequest('bb-2'), 'still held');
  Held := '';
  RetryStuckRequest(WorkspaceDir + 'b', 'bb-2');
  Check((StuckRequests = '') and not FileExists(StuckRequestsPath(0)), 'forgotten');
end.
""", encoding="utf-8")
    built = subprocess.run([fpc, "t.pas"], cwd=tmp_path, capture_output=True, text=True)
    assert built.returncode == 0, built.stdout[-2000:]
    exe = tmp_path / ("t.exe" if os.name == "nt" else "t")
    work = tmp_path / "work"
    work.mkdir()
    ran = subprocess.run([str(exe), str(work)], capture_output=True, text=True)
    assert ran.returncode == 0, ran.stdout


def test_only_a_listed_file_counts_as_taken(tmp_path):
    assert not left_undeleted(tmp_path, RID)
    (tmp_path / TAKEN_FILE).write_text(f"|{RID.upper()}|", encoding="utf-8")
    assert left_undeleted(tmp_path, RID)
    assert not left_undeleted(tmp_path, RID[:-1])


def test_a_halt_is_found_behind_an_undeleted_request(tmp_path):
    (tmp_path / f"progress_{RID}.json").write_text("{}", encoding="utf-8")
    (tmp_path / f"request_{RID}.json").write_text("{}", encoding="utf-8")
    assert not halted_request(tmp_path)
    (tmp_path / TAKEN_FILE).write_text(f"|{RID.upper()}|", encoding="utf-8")
    assert halted_request(tmp_path)


def test_a_request_that_ran_is_not_reported_withdrawn(tmp_path, monkeypatch):
    from eda_agent import config as config_module
    monkeypatch.setattr(config_module, "config",
                        config_module.config.model_copy(update={"workspace_dir": tmp_path}))
    bridge = AltiumBridge()

    def poll(request_id, timeout):
        (tmp_path / TAKEN_FILE).write_text(f"|{request_id.upper()}|", encoding="utf-8")
        raise AltiumTimeoutError("No response within 1s", details={})
    monkeypatch.setattr(bridge, "_poll_response", poll)
    try:
        with pytest.raises(AltiumTimeoutError) as info:
            bridge._execute_command("pcb.move_component", {"x": "1"}, 1.0)
    finally:
        bridge.detach()
    assert info.value.details["request_withdrawn"] is False
