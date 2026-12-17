# SPDX-License-Identifier: Apache-2.0
# Copyright (c) 2026 George Saliba <george.saliba@salitronic.com>
"""sch_relink_components: a dry run shows the new link, and a sheet that is
not open does not fail a call whose parts were all found.

SEEN relinking ten parts to a new footprint: dry_run answered with
``after`` equal to ``before``, so it previewed nothing; and all_sheets
answered success false, every part having been matched, because five sheets
without any of them were not open.
"""
from __future__ import annotations

import asyncio

import pytest

from eda_agent.tools import generic as mod

BEFORE = {"lib_ref": "Q_OLD", "source_library": "Old.SchLib", "design_item_id": "Q_OLD",
          "library_identifier": "", "database_table": "T", "use_db_table_name": True,
          "use_library_name": True, "footprint": "SOT23", "footprint_library": "Old.PcbLib"}


class _Refused(Exception):
    code = "SHEET_NOT_OPEN"


@pytest.fixture
def relink(monkeypatch):
    on_sheet = {"a.SchDoc": ["Q1"], "b.SchDoc": ["Q2"]}

    class _Bridge:
        async def send_command_async(self, command, params=None, **kw):
            if command == "project.get_documents":
                return {"documents": [{"file_path": p, "document_kind": "SCH"}
                                      for p in ("a.SchDoc", "b.SchDoc", "c.SchDoc")]}
            sheet = params["sheet_path"] or "a.SchDoc"
            if sheet not in on_sheet:
                raise _Refused(f"{sheet} is not open")
            parts = [{"designator": d, "before": dict(BEFORE), "after": dict(BEFORE)}
                     for d in on_sheet[sheet] if d in params["designators"].split(",")]
            return {"success": True, "sheet_path": sheet, "matched": len(parts),
                    "changed": 0, "failed": 0, "parts": parts}

    tools = {}

    class _Capture:
        def tool(self, *a, **k):
            return lambda fn: tools.setdefault(fn.__name__, fn)

    mod.register_generic_tools(_Capture())
    monkeypatch.setattr(mod, "get_bridge", lambda: _Bridge())
    return lambda names, **kw: asyncio.run(tools["sch_relink_components"](names, **kw))


def test_a_dry_run_shows_the_footprint_it_would_set(relink):
    out = relink(["Q1"], footprint="SOT23-3", footprint_library="C:\\libs\\New.PcbLib",
                 dry_run=True)
    part = out["parts"][0]
    assert part["before"]["footprint"] == "SOT23"
    assert part["after"] == {**BEFORE, "footprint": "SOT23-3", "footprint_library": "New.PcbLib"}
    assert out["would_change"] == 1 and out["changed"] == 0


def test_a_dry_run_shows_a_symbol_link_as_the_script_writes_it(relink):
    out = relink(["Q1"], library_path="C:/libs/New.SchLib", lib_ref="Q_NEW", dry_run=True)
    assert out["parts"][0]["after"] == {
        **BEFORE, "lib_ref": "Q_NEW", "source_library": "New.SchLib",
        "design_item_id": "Q_NEW", "database_table": "", "use_db_table_name": False}


def test_a_dry_run_that_changes_nothing_says_so(relink):
    out = relink(["Q1"], footprint="SOT23", dry_run=True)
    assert out["would_change"] == 0


def test_a_real_run_keeps_the_scripts_own_read_back(relink):
    out = relink(["Q1"], footprint="SOT23-3")
    assert out["parts"][0]["after"] == BEFORE and "would_change" not in out


def test_closed_sheets_do_not_fail_a_call_that_found_every_part(relink):
    out = relink(["Q1", "Q2"], footprint="SOT23-3", all_sheets=True)
    assert out["success"] is True and out["not_found"] == []
    assert out["sheets_not_open"] == ["c.SchDoc"]


def test_a_part_not_found_still_fails_and_names_the_closed_sheet(relink):
    out = relink(["Q1", "Q9"], footprint="SOT23-3", all_sheets=True)
    assert out["success"] is False and out["not_found"] == ["Q9"]
    assert out["sheets_not_open"] == ["c.SchDoc"]
