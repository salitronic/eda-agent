# SPDX-License-Identifier: Apache-2.0
# Copyright (c) 2026 George Saliba <george.saliba@salitronic.com>
"""The tools that take a package say it is read in the session's unit.

A package, a land-pattern spec and the drafting rules are documents of mm
inside the tools and are converted from the session's unit on the way in.
The texts said mm, or nothing: in a mil session a body of 5, read off a
datasheet in mm, reached the tool as 0.127 mm.
"""
from __future__ import annotations

import ast
from pathlib import Path

import pytest

from eda_agent import lengths
from eda_agent import tools as tools_package

_TOOLS = Path(tools_package.__file__).parent
TAKERS = ("package", "spec_json")


def _takers():
    for path in sorted(_TOOLS.glob("*.py")):
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if isinstance(node, ast.AsyncFunctionDef) and any(
                    d for d in node.decorator_list if "tool" in ast.dump(d)):
                names = {a.arg for a in node.args.args + node.args.kwonlyargs}
                if names & set(TAKERS):
                    yield path.stem, node.name, ast.get_docstring(node) or ""


def test_every_tool_that_takes_one_says_so():
    found = list(_takers())
    assert len(found) >= 7
    for module, tool, text in found:
        flat = " ".join(text.lower().split())
        assert "session's unit" in flat, f"{module}.{tool}"
        assert "json text, in mm" not in flat, f"{module}.{tool}"


@pytest.mark.parametrize("key", ["package", "spec_json", "drafting"])
def test_the_document_is_converted_from_the_sessions_unit(key):
    given = {key: {"body_x": 5}}
    assert lengths.args_in("lib_create_footprint_from_package", given, "mm", {key}) == given
    out = lengths.args_in("lib_create_footprint_from_package", given, "mil", {key})
    assert out[key]["body_x"] == pytest.approx(0.127)
