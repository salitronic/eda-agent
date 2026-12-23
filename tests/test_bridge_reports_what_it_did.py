# SPDX-License-Identifier: Apache-2.0
# Copyright (c) 2026 George Saliba <george.saliba@salitronic.com>
"""Handlers that say what they really did, and count what is really there."""
from __future__ import annotations

import re
from pathlib import Path

import pytest

from eda_agent import safety
from tests.pascal_source import load

ALTIUM = Path(__file__).resolve().parents[1] / "scripts" / "altium"


def _body(unit: str, name: str) -> str:
    return load(ALTIUM / unit, minimum=5)[name]


def _code(unit: str, name: str) -> str:
    """The body without its comments; a brace inside a string is no comment."""
    return re.sub(r"('[^'\n]*')|\{[^}]*\}|//[^\n]*",
                  lambda m: m.group(1) or " ", _body(unit, name))


def test_a_clash_search_does_not_move_the_outer_walk():
    body = _code("Audit.pas", "Audit_FindDesignatorCollisions")
    count = body[body.index("While AtPos > 0 Do"):body.index("ReportedSet := ReportedSet")]
    assert "HitStart" in count and "Pos1" not in count and "Pos2" not in count
    assert body.count("Pos1 := Pos2 + 1;") == 1


def test_the_parts_of_one_device_are_no_clash():
    body = _code("Audit.pas", "Audit_FindDesignatorCollisions")
    assert "SchComp.CurrentPartID" in body and "PartsSeen" in body


def test_mpn_records_and_their_group_key_use_one_separator():
    body = _code("Audit.pas", "Audit_FindMpnInconsistencies")
    assert "GroupKey := LibRef + '~' + Comment + '~';" in body
    assert "LibRef + '~' + Comment\n" in body


def test_a_net_label_is_told_from_itself_by_address():
    body = _code("Audit.pas", "Audit_FindNetLabelConflicts")
    assert "Hit.I_ObjectAddress <> Obj.I_ObjectAddress" in body
    assert "Hit <> Obj" not in body


def test_constraint_groups_are_read_from_the_project_document():
    body = _code("Generic.pas", "Gen_GetConstraintGroups")
    assert "Doc := DMDocumentForPath(SchDoc.DocumentName);" in body


def test_deselect_follows_the_document_in_front():
    body = _code("Generic.pas", "Gen_DeselectAll")
    assert body.index("DM_FocusedDocument") < body.index("GetCurrentSchDocument")
    assert "(Kind <> 'PCB') And (Kind <> 'PCBLIB')" in body
    assert "still_selected" in body


@pytest.mark.parametrize("unit,name", [
    ("Utils.pas", "PcbDeselectAll"), ("Generic.pas", "Gen_DeselectAll")])
def test_what_the_deselect_command_leaves_is_cleared_and_counted(unit, name):
    body = _code(unit, name)
    command = body.index("RunProcess('PCB:DeSelect')")
    assert command < body.index(".Selected := False") < body.rindex("SelectecObjectCount")


def test_the_generic_unit_does_not_call_the_shared_deselect():
    """With that call Altium does not load the unit, and says nothing."""
    text = re.sub(r"\{[^}]*\}", " ", (ALTIUM / "Generic.pas").read_text(encoding="utf-8"))
    assert "PcbDeselectAll(" not in text


def test_violation_types_end_at_the_first_empty_description():
    assert "If Desc = '' Then Exit;" in _code("Project.pas", "ErcLastKind")
    for name in ("ErcKindFromText", "Proj_GetErcLevels", "Proj_SetErcLevels"):
        assert "ErcLastKind(Workspace)" in _code("Project.pas", name), name


def test_a_read_never_compiles_a_library_package():
    smart = _code("Main.pas", "SmartCompile")
    assert smart.index("IsLibraryPackage(Project) Then Exit;") < smart.index("Project.DM_Compile;")
    for name in ("Proj_Compile", "Proj_ForceRecompile", "ForceRecompileIfRequested"):
        assert "CompileNow(Project);" in _code("Project.pas", name), name


def test_an_unknown_net_is_not_added_to_a_class():
    body = _code("PCB.pas", "PCB_CreateNetClass")
    assert body.index("FindNetByName(Board, NetName) = Nil") < body.index("AddMemberByName(NetName)")
    assert "unknown_nets" in body


def test_a_pair_name_is_used_once():
    body = _code("PCB.pas", "PCB_CreateDiffPair")
    assert body.index("'EXISTS'") < body.index("PCBObjectFactory(eDifferentialPairObject")


@pytest.mark.parametrize("name", ["PCB_TrimExtendTrack", "PointsNearC"])
def test_coordinate_products_start_from_a_real(name):
    body = _code("PCB.pas", name)
    assert "* 1.0)" in body
    assert "dxv * dxv" not in body and "dx * dx +" not in body


def test_stitching_refuses_a_step_that_cannot_finish():
    body = _code("PCB.pas", "PCB_PlaceStitchingVias")
    walk = body.index("While PY <= Y2 Do")
    assert body.index("If Spacing < 1 Then") < walk and body.index("> 200000") < walk


def test_a_symbol_part_is_read_from_pins_and_drawing_only():
    body = _code("Library.pas", "SymbolPartPrint")
    assert body.index("AddFilter_ObjectSet") < body.index("OwnerPartId")


@pytest.mark.parametrize("name", ["Proj_GenerateOutput", "Proj_ExportDXF"])
def test_an_output_with_no_unattended_route_claims_nothing(name):
    body = _code("Project.pas", name)
    assert "RunProcess(" not in body
    assert '"generated":false' in body and '"generated":true' not in body


@pytest.mark.parametrize("command", [
    "project.vcs_binding", "project.step_options", "project.project_setup"])
def test_reads_and_exporter_settings_leave_no_edit_mark(command):
    assert safety.command_leaves_documents(command)


def test_a_true_that_arrives_as_the_number_one_is_written_true():
    assert "If Value <> False Then Result := 'true'" in _code("Utils.pas", "BoolToJsonStr")


def test_project_setup_marks_the_project_it_changed():
    assert "If Changed Then MarkDocDirtyByPath(Project.DM_ProjectFullPath);" in _code(
        "Project.pas", "Proj_ProjectSetup")
