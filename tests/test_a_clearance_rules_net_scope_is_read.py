# SPDX-License-Identifier: Apache-2.0
# Copyright (c) 2026 George Saliba <george.saliba@salitronic.com>
"""A clearance rule for copper of one net says nothing about two nets.

The board read sent no net scope, so the offline check took the first rule
whose object scopes fit. With a 2 mil rule for the same net above the 8 mil
one for different nets, two nets 3 mil apart passed. The approval of the rules
did not see a changed net scope either.
"""
from __future__ import annotations

import asyncio
from pathlib import Path

import pytest

from eda_agent.export import drc_rules
from eda_agent.layout.model import LayoutBoard, Rule
from eda_agent.layout.read_altium import _rules
from eda_agent.layout.route.params import RouteRules
from eda_agent.layout.rules import ObjectFacts, RuleSet

from tests.pascal_source import load

_PCB_PAS = Path(__file__).resolve().parents[1] / "scripts" / "altium" / "PCB.pas"


def _board(first_scope="same_net"):
    values = {"gap": 2.0, **({"net_scope": first_scope} if first_scope else {})}
    return LayoutBoard(name="b", rules=[
        Rule("Same", "0", priority=1, values=values, descriptor="Clearance Constraint (Gap=2mil)"),
        Rule("Other", "0", priority=2, values={"gap": 8.0, "net_scope": "different_nets"},
             descriptor="Clearance Constraint (Gap=8mil)")])


def _facts(net):
    return ObjectFacts("track", net, frozenset(), "Top Layer", "", False, False, "", "")


def test_a_same_net_rule_is_passed_over_for_two_nets():
    rs = RuleSet.from_board(_board())
    assert rs.binary("clearance", _facts("A"), _facts("B")).rule.name == "Other"
    assert rs.binary("clearance", _facts("A"), _facts("")).rule.name == "Other"
    assert rs.binary("clearance", _facts("A"), _facts("A")).rule.name == "Same"
    assert rs.default_clearance() == 8.0


@pytest.mark.parametrize("scope", ["", "any_net", "different_nets"])
def test_every_other_rule_governs_by_priority_as_before(scope):
    rs = RuleSet.from_board(_board(scope))
    assert rs.binary("clearance", _facts("A"), _facts("B")).rule.name == "Same"
    assert rs.default_clearance() == 2.0


def test_the_router_never_keeps_the_same_net_gap_from_another_net():
    a, b = 1, 2
    board = _board()
    rules = RouteRules(board, RuleSet.from_board(board), {"A": a, "B": b})
    # A net's distance to itself is kept for the nets that are alike.
    rules.pair_clearance(a, a)
    assert rules.pair_clearance(a, b) == 8.0


def test_the_read_keeps_the_scope_a_word_and_the_gap_a_length():
    rules, _ = _rules({"rules": [{"name": "C", "kind": 0}],
                       "typed": [{"name": "C", "gap": 80000, "net_scope": "same_net"}]})
    assert rules[0].values == {"gap": 8.0, "net_scope": "same_net"}


def test_both_reads_send_the_scope_of_clearance_rules():
    units = load(_PCB_PAS, minimum=10)
    for name in ("PCB_GetDesignRules", "LmRulesSection"):
        body = " ".join(units[name].split())
        assert "Try ScopeWord := NetScopeWord(ClearRule.NetScope);" in body, name
        assert '"net_scope":"' in body, name


def _row(**kw):
    return {"name": "C", "priority": 1, "gap_mm": 0.2, **kw}


@pytest.mark.parametrize("before, after, loosened", [
    ("any_net", "different_nets", True), ("different_nets", "same_net", True),
    ("different_nets", "any_net", False), ("same_net", "different_nets", None)])
def test_a_changed_scope_is_a_change_to_the_approved_rules(before, after, loosened):
    (change,) = drc_rules.diff([_row(net_scope=before)], [_row(net_scope=after)])
    assert change["change"] == "net_scope" and change["loosened"] is loosened


def test_rules_approved_before_the_scope_was_read_are_not_changed_by_it():
    old, now = [_row()], [_row(net_scope="different_nets")]
    assert drc_rules.diff(old, now) == []
    assert drc_rules.not_recorded(old, now) == ["net_scope"]
    assert drc_rules.not_recorded(now, old) == ["net_scope"]
    assert drc_rules.not_recorded(now, now) == []


def test_a_pass_says_when_the_scope_was_not_compared(tmp_path):
    board = tmp_path / "b.PcbDoc"
    drc_rules.write_baseline(str(board), [_row()])

    class Bridge:
        async def send_command_async(self, command, params=None, timeout=None):
            if command == "pcb.get_design_rules":
                return {"rules": [_row(net_scope="same_net")], "board_path": str(board)}
            return {"objects": []}

    result = {"drc_confirmed": True, "violation_count": 0, "board_path": str(board)}
    asyncio.run(drc_rules.enrich_drc(Bridge(), result))
    assert result["verdict"].startswith("pass")
    assert "net_scope" in result["verdict_reason"]
