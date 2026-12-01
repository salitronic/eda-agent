# SPDX-License-Identifier: Apache-2.0
# Copyright (c) 2026 George Saliba <george.saliba@salitronic.com>
# Copyright (c) 2026 Vincent Himpe
"""project.add_document says success only when the project lists the file (#490).

A call with no document_path answered success and saved the project with
nothing added; so did any add Altium did not take. The handler now refuses
an empty or relative path before it changes anything, does not add a file
the project already lists, and reads the project's own list after the add:
a file it does not name is NOT_ADDED and the project is not saved.
"""
from __future__ import annotations

import re
from pathlib import Path

from tests.altium_simulator import AltiumSimulator

SCRIPTS = Path(__file__).resolve().parents[1] / "scripts" / "altium"


def _routine(unit: str, name: str) -> str:
    code = (SCRIPTS / unit).read_text(encoding="utf-8", errors="replace")
    start = re.search(rf"(?mi)^(?:Function|Procedure) {name}\b", code)
    assert start, f"missing {name} in {unit}"
    end = re.search(r"(?m)^End;", code[start.start():])
    return code[start.start():start.start() + end.end()]


BODY = _routine("Project.pas", "Proj_AddDocument")
ADD = BODY.index("Project.DM_AddSourceDocument(DocumentPath);")


def test_an_empty_path_is_refused_before_the_project_is_touched():
    refusal = BODY.index("'MISSING_PARAM'")
    assert BODY.index("If DocumentPath = '' Then") < refusal < ADD
    assert refusal < BODY.index("Workspace := GetWorkspace;")


def test_a_path_that_is_not_full_is_refused_before_the_add():
    check = BODY.index("Why := EnsurePathProblem(DocumentPath, False);")
    assert check < BODY.index("'BAD_PARAM'") < ADD


def test_a_file_already_listed_is_not_added_again():
    before = BODY.index("If EnsureMember(Project, DocumentPath) Then")
    assert before < ADD
    assert '"already_listed":true' in BODY[before:ADD]
    assert "Exit;" in BODY[before:ADD]


def test_the_project_list_is_read_after_the_add_and_before_any_save():
    after = BODY.index("If Not EnsureMember(Project, DocumentPath) Then", ADD)
    refusal = BODY.index("'NOT_ADDED'", after)
    assert refusal < BODY.index("SaveProjectFile(Project)")
    # both success replies say the file was added
    assert BODY.count('"added":true') == 2


def test_the_skip_of_the_save_is_kept():
    skip = BODY.index("'save_project')) = 'false'")
    assert ADD < skip < BODY.index("SaveProjectFile(Project)")


def test_the_simulator_refuses_an_empty_path_too(tmp_path):
    sim = AltiumSimulator(str(tmp_path))
    reply = sim._dispatch("project.add_document", {"document_path": "  "}, "t1")
    assert '"MISSING_PARAM"' in reply
