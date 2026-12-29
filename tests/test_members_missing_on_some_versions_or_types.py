# SPDX-License-Identifier: Apache-2.0
# Copyright (c) 2026 George Saliba <george.saliba@salitronic.com>
"""A member some Altium versions or object types lack is asked for only where
it exists, and a restart uses the script project the loop ran from.

An undeclared member stops the script in a box no Try catches, so a version
or type check has to come before it. The name of a parameter set or probe
goes through the generic layer, and obj_copy runs a command the schematic
editor has.
"""
from __future__ import annotations

import subprocess
from pathlib import Path

import pytest

from eda_agent import cli, sch_members
from eda_agent.bridge import script_crash
from tests.test_handlers_verify_their_outcome import _body, _decommented, _src


def _fn(unit: str, func: str) -> str:
    return _decommented(_body(_src(unit), func))


@pytest.mark.parametrize("unit, func, gate, member", [
    ("Project.pas", "Proj_GetCompileFreshness", "If AltiumVersionCode(0) >= 2611 Then",
     "DM_ExistingViolationCount"),
    ("PCB.pas", "PcbPartParameters", "If AltiumVersionCode(0) >= 2611 Then",
     "CreatePrimitiveParametersWithoutVariant"),
    ("Utils.pas", "ViaStructureSet", "If AltiumVersionCode(0) < 2600 Then Exit;",
     "ViaStructureType :="),
    ("Utils.pas", "ViaStructureOf", "(Code < 2500) Then Exit;", "Via.ViaStructure"),
    # IServerDocument.FileName does not exist before AD 25 (measured AD
    # 20.0.13): every read of it gates on ServerDocHasFileName first. The
    # gate must precede the member in the body, and Pascal's And does not
    # short-circuit, so the member must not sit inside a condition.
    ("StatusForm.pas", "EdFrontPath", "If ServerDocHasFileName(0) Then", "Doc.FileName"),
    ("Application.pas", "EnsureFrontPath", "If Not ServerDocHasFileName(0) Then",
     "OwnerDocument.FileName"),
    ("Application.pas", "App_GetActiveDocument", "If ServerDocHasFileName(0) Then",
     "ServerDoc.FileName"),
    ("Application.pas", "App_CloseDocument", "If ServerDocHasFileName(0) Then",
     "ServerDoc.FileName"),
    ("Application.pas", "App_SetActiveDocument", "If ServerDocHasFileName(0) Then",
     "ServerDoc.FileName"),
    ("Main.pas", "DocServerPath", "If ServerDocHasFileName(0) Then", "ServerDoc.FileName"),
    ("Utils.pas", "CurrentFocusedDocPath", "If ServerDocHasFileName(0) Then",
     "OwnerDocument.FileName"),
    ("Generic.pas", "Gen_LaunchCommand", "ServerDocHasFileName(0)", "ServerDoc.FileName"),
    ("Project.pas", "Proj_ExportMultiboard", "If ServerDocHasFileName(0) Then",
     "OwnerDocument.FileName"),
])
def test_the_version_is_checked_before_the_member(unit, func, gate, member):
    body = _fn(unit, func)
    assert gate in body
    assert body.index(gate) < body.index(member)


def test_ismirrored_is_asked_only_of_types_that_have_it():
    types = sch_members.TYPES_BY_MEMBER["IsMirrored"]
    assert {"eSchComponent", "eNetLabel", "eLabel", "ePowerObject"} <= set(types)
    assert sch_members.member_refusal("eWire", "IsMirrored")
    assert sch_members.member_refusal("eParameterSet", "IsMirrored")


@pytest.mark.parametrize("kind", ["eParameterSet", "eProbe"])
def test_a_directive_answers_to_its_name(kind):
    assert kind in _fn("Generic.pas", "SchObjectHasName")


def test_copy_runs_the_schematic_editors_copy():
    body = _fn("Generic.pas", "Gen_CopyObjects")
    assert "CopyToClipboard" not in body
    assert "ProcessRun := 'Sch:Copy';" in body
    at = body.index("RunProcess(ProcessRun)")
    assert body.index("ResetParameters;") < at
    assert body.index("AddStringParameter('ClipboardMode', 'ClipboardRing')") < at
    assert '"process":"' in body


@pytest.fixture()
def no_projects(monkeypatch):
    monkeypatch.setattr(script_crash, "_open_projects", [])


def _restart_command(monkeypatch) -> list:
    seen: list = []

    def run(command, **_kw):
        seen.extend(command)
        return subprocess.CompletedProcess(command, 0, "ok", "")

    monkeypatch.setattr(script_crash.subprocess, "run", run)
    assert script_crash.restart_loop()["restarted"] is True
    return seen


def test_a_restart_uses_the_project_the_loop_reported(tmp_path, monkeypatch, no_projects):
    project = tmp_path / "Altium_API.PrjScr"
    project.write_text("", encoding="utf-8")
    script_crash.note_script_projects([str(project)])
    command = _restart_command(monkeypatch)
    assert command[command.index("--prjscr") + 1] == str(project)


@pytest.mark.parametrize("paths", [None, [], ["C:/gone/Altium_API.PrjScr"], ["a", "b"]])
def test_a_restart_without_one_known_project_names_none(paths, monkeypatch, no_projects):
    script_crash.note_script_projects(paths)
    assert "--prjscr" not in _restart_command(monkeypatch)


def test_a_later_ping_without_projects_keeps_the_known_one(no_projects):
    script_crash.note_script_projects(["x"])
    script_crash.note_script_projects(None)
    assert script_crash._open_projects == ["x"]


def test_every_ping_reply_is_noted():
    text = Path(script_crash.__file__).with_name("altium_bridge.py").read_text(encoding="utf-8")
    assert 'note_script_projects(data.get("script_projects"))' in text


def test_the_registered_folder_that_holds_the_project_is_the_default(tmp_path, monkeypatch):
    gone, here = tmp_path / "gone", tmp_path / "here"
    here.mkdir()
    (here / "Altium_API.PrjScr").write_text("", encoding="utf-8")
    monkeypatch.setattr(cli, "get_registered_scripts_dirs", lambda: [gone, here])
    assert cli.get_default_scripts_dest() == here
    monkeypatch.setattr(cli, "get_registered_scripts_dirs", lambda: [gone])
    assert cli.get_default_scripts_dest() == gone
