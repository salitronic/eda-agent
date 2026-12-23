# SPDX-License-Identifier: Apache-2.0
# Copyright (c) 2026 George Saliba <george.saliba@salitronic.com>
"""A DRC names the rules that are on but that its batch check skipped.

Altium checks a rule in a batch run only when the rule's kind is ticked
for it, and nothing on the rule itself says whether it is. A clean result
then reads as if the rule had passed. The report has a row for every rule
checked, so a rule that is on, of a kind the report can hold, with no row
of its kind, was skipped. All rules are synthetic.
"""
from __future__ import annotations

import asyncio
import copy

import pytest

from eda_agent.export import drc_rules

CLEAR = {"name": "Clearance", "enabled": True, "drc_enabled": True,
         "descriptor": "Clearance Constraint (Gap=6mil) (All),(All)"}
BODIES = {"name": "ComponentClearance", "enabled": True, "drc_enabled": True,
          "descriptor": "Component Clearance Constraint ( Horizontal Gap = 10mil, "
                        "Vertical Gap = 10mil ) (All),(All) "}
FANOUT = {"name": "Fanout", "enabled": True, "drc_enabled": True,
          "descriptor": "Fanout Control Rule ( (All) )"}


def _row(rule, violations=0):
    return {"rule": rule["descriptor"].strip(), "violations": violations}


class _Bridge:
    def __init__(self, board, rules):
        self.board, self.rules = str(board), rules

    async def send_command_async(self, command, params=None, timeout=None):
        if command == "pcb.get_design_rules":
            return {"rules": copy.deepcopy(self.rules), "board_path": self.board}
        if command == "generic.query_objects":
            return {"objects": []}
        raise AssertionError(command)


def _drc(monkeypatch, bridge, rows, stopped=False, **kw):
    monkeypatch.setattr("eda_agent.export.drc_report.read_drc_report",
                        lambda path: {"counts": {}, "rules": copy.deepcopy(rows),
                                      "rules_add_up": True, "stopped_at_limit": stopped,
                                      "violation_limit": 500})
    result = {"drc_confirmed": True, "violation_count": 0, "violations": [],
              "report_path": "x.html", "board_path": bridge.board, **kw}
    asyncio.run(drc_rules.enrich_drc(bridge, result))
    return result


def test_a_rule_that_is_on_but_not_ticked_for_the_batch_check_is_named(tmp_path, monkeypatch):
    board = tmp_path / "B.PcbDoc"
    out = _drc(monkeypatch, _Bridge(board, [CLEAR, BODIES, FANOUT]), [_row(CLEAR)])
    assert out["rules"]["not_checked"] == [
        {"rule": "ComponentClearance", "why": drc_rules.NOT_IN_BATCH},
        {"rule": "Fanout", "why": "not in Altium's report"}]
    assert out["rules"]["not_in_batch"] == ["Component Clearance Constraint"]
    assert "Component Clearance Constraint" in out["verdict_reason"]
    assert "Fanout" not in out["verdict_reason"]


def test_a_ticked_kind_is_not_called_unticked():
    out = drc_rules.not_checked([CLEAR, BODIES], [_row(CLEAR), _row(BODIES)])
    assert out == []
    # A second rule of a kind the report does list was missed for another
    # reason than the kind's tick.
    second = dict(BODIES, name="Tall", descriptor="Component Clearance Constraint "
                                                  "( Horizontal Gap = 40mil ) (All),(All)")
    assert drc_rules.not_checked([BODIES, second], [_row(BODIES)]) == [
        {"rule": "Tall", "why": "not in Altium's report"}]


@pytest.mark.parametrize("rows, complete", [([_row(CLEAR)], False), ([], True)])
def test_a_report_cut_short_or_empty_does_not_say_what_was_ticked(rows, complete):
    out = drc_rules.not_checked([BODIES], rows, complete=complete)
    assert out == [{"rule": "ComponentClearance", "why": "not in Altium's report"}]


def test_a_report_altium_cut_short_reaches_that_check(tmp_path, monkeypatch):
    board = tmp_path / "B.PcbDoc"
    out = _drc(monkeypatch, _Bridge(board, [CLEAR, BODIES]), [_row(CLEAR)], stopped=True)
    assert out["verdict"] == "incomplete"
    assert out["rules"]["not_in_batch"] == []


def test_a_rule_switched_off_keeps_its_own_reason():
    off = dict(BODIES, enabled=False)
    out = dict(BODIES, name="Out", drc_enabled=False)
    assert drc_rules.not_checked([off, out], [_row(CLEAR)]) == [
        {"rule": "ComponentClearance", "why": "disabled"},
        {"rule": "Out", "why": "switched out of DRC"}]
