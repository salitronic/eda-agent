# SPDX-License-Identifier: Apache-2.0
# Copyright (c) 2026 George Saliba <george.saliba@salitronic.com>
"""Saving one project's members starts a fresh save pass and writes the
project file. A document saved earlier in the session stayed in the pass's
seen list and was skipped, and a variant change leaves the project's
modified flag unset, so proj_close with save raised Altium's Unsaved
Changes prompt for both and blocked the bridge."""
from __future__ import annotations

from pathlib import Path

import pytest

ALTIUM = Path(__file__).resolve().parents[1] / "scripts" / "altium"
PROJECT = (ALTIUM / "Project.pas").read_text(encoding="utf-8-sig")


def _routine(name: str) -> str:
    at = PROJECT.index(f"Function {name}(")
    return PROJECT[at:PROJECT.index("\nEnd;", at)]


@pytest.mark.parametrize("name", ["Proj_Close", "Proj_Save", "Proj_DeleteVariant"])
def test_each_project_save_clears_the_seen_list_first(name):
    body = _routine(name)
    saves = body.index("SaveProjectMembers(Project)")
    assert body.rfind("SavePassSeen := '';", 0, saves) != -1


@pytest.mark.parametrize("name", ["Proj_Close", "Proj_DeleteVariant"])
def test_the_project_file_is_written_after_its_members(name):
    body = _routine(name)
    assert body.index("SaveProjectMembers(Project)") < body.index("SaveProjectFile(Project)")


def test_close_writes_the_project_file_only_when_saving():
    body = _routine("Proj_Close")
    saving = body.index("If SaveFirst Then")
    discard = body.index("Discarded := DiscardProjectMembers(Project);")
    assert saving < body.index("SaveProjectFile(Project)") < discard
