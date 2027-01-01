# SPDX-License-Identifier: Apache-2.0
# Copyright (c) 2026 George Saliba <george.saliba@salitronic.com>
"""pcb_set_rule_properties(enabled=False) switches the rule off.

It wrote Rule.Enabled, which Altium does not keep: the reply counted one
property updated, the rule read enabled again, and the check still ran it. The
box in the Rules editor is DRCEnabled.
"""
from __future__ import annotations

from pathlib import Path

import pytest

from tests.pascal_source import load

_PCB = Path(__file__).resolve().parents[1] / "scripts" / "altium" / "PCB.pas"


@pytest.fixture(scope="module")
def units():
    return {k: " ".join(v.split()) for k, v in load(_PCB, minimum=10).items()}


def test_the_switch_is_written_and_read_back(units):
    body = units["PCB_SetRuleProperties"]
    write = body.index("Rule.DRCEnabled := RuleOn;")
    read = body.index("RuleTook := (Rule.DRCEnabled = RuleOn);")
    count = body.index("If RuleTook Then Begin Inc(UpdatedCount);")
    assert write < read < count
    assert "',\"enabled_not_applied\":true'" in body
    assert "IntToStr(UpdatedCount) + EnabledReport" in body
    # The flag Altium drops is set on, never off.
    assert "Rule.Enabled := True;" in body
    assert body.count("Rule.Enabled :=") == 1


def test_the_reads_say_it(units):
    assert "',\"drc_enabled\":' + BoolToJsonStr(Rule.DRCEnabled)" in units["PCB_GetRuleProperties"]
    rules = units["LmRulesSection"]
    assert "RuleOn := RuleOn And Rule.DRCEnabled;" in rules
    assert "',\"enabled\":' + BoolToJsonStr(RuleOn)" in rules
