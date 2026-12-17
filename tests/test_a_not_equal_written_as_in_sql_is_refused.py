# SPDX-License-Identifier: Apache-2.0
# Copyright (c) 2026 George Saliba <george.saliba@salitronic.com>
"""A filter condition written with <> or == is refused, not read as < or =.

SEEN: obj_query ePin with filter ``Electrical<>passive`` answered count 0
for a sheet with 32 pins that are not passive. The operator was read as <
and the value as ">passive", which nothing is below. A silent 0 reads as
"nothing to change".
"""
from __future__ import annotations

import pytest

from eda_agent.tools.generic import bad_filter, filter_problem


@pytest.mark.parametrize("cond, instead", [
    ("Electrical<>passive", "Electrical!=passive"),
    ("Electrical==passive", "Electrical=passive")])
def test_it_is_refused_with_the_operator_to_use(cond, instead):
    assert filter_problem(cond) == cond
    assert filter_problem(f"Name=A|{cond}") == cond
    assert instead in bad_filter(cond)["error"]


@pytest.mark.parametrize("cond", [
    "Electrical!=passive", "X<100", "X<=100", "X>=100", "X>100",
    "Name~R*", "Name!~R*", "Text=a>b", "Text=<none>", "Text=",
    "Text!=<>", "Text~<>*"])
def test_the_operators_it_has_are_unchanged(cond):
    assert filter_problem(cond) == ""
