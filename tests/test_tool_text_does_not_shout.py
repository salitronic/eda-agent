# SPDX-License-Identifier: Apache-2.0
# Copyright (c) 2026 George Saliba <george.saliba@salitronic.com>
"""Text the model reads states rules plainly, without capitals for emphasis.

Tool descriptions, argument descriptions, the server instructions and the
document briefings reach the model on every session. Words such as MUST,
NEVER or CRITICAL, and sentences written in capitals, push it to apply a
rule more broadly and more anxiously than the rule asks; a rule that says
when it applies and why is followed as well without them.

Acronyms and pin or package lists (GND, VCC, SOIC, BOM) are not emphasis
and stay in capitals.
"""
from __future__ import annotations

import asyncio
import re

import pytest
from mcp.server.fastmcp import FastMCP

from eda_agent.briefings import KINDS, briefing
from eda_agent.server import build_server_instructions
from eda_agent.tools import register_backend

BACKENDS = ("altium", "easyeda", "kicad")

BOOSTER = re.compile(
    r"\b(IMPORTANT|MUST|NEVER|ALWAYS|CRITICAL|MANDATORY|REQUIRED|WARNING|NOTE)\b")
# Three or more capitalised words in a row. Joined by spaces they are a
# sentence written in capitals; separated by commas they are a list of
# names (GND, VCC, VBAT or an enum's values).
CAPS_RUN = re.compile(r"\b[A-Z][A-Z'-]+(?:,? [A-Z][A-Z'-]+){2,}\b")


def _is_a_list(run: str) -> bool:
    return re.fullmatch(r"[A-Z'-]+(?:, [A-Z'-]+)+", run) is not None


def shouting(text: str) -> list[str]:
    found = [m.group(0) for m in BOOSTER.finditer(text)]
    found += [m.group(0) for m in CAPS_RUN.finditer(text)
              if not _is_a_list(m.group(0))]
    return found


def test_the_check_sees_both_kinds():
    assert shouting("You MUST read it.") == ["MUST"]
    assert shouting("THE COUNT IS READ, NOT GUESSED.") != []
    assert shouting("Pins GND, VCC, SOIC and BOM stay as they are.") == []


@pytest.mark.parametrize("backend", BACKENDS)
def test_tool_and_argument_descriptions(backend):
    mcp = FastMCP(backend)
    register_backend(mcp, backend, "full")
    loud = {}
    for tool in asyncio.run(mcp.list_tools()):
        found = shouting(tool.description or "")
        for name, prop in (tool.inputSchema.get("properties") or {}).items():
            found += shouting(prop.get("description") or "")
        if found:
            loud[tool.name] = found
    assert not loud, loud


@pytest.mark.parametrize("backend", BACKENDS)
@pytest.mark.parametrize("toolset", ["full", "minimal"])
def test_server_instructions(backend, toolset):
    assert not shouting(build_server_instructions(toolset, backend))


@pytest.mark.parametrize("backend", BACKENDS)
def test_briefings(backend):
    loud = {k: shouting(str(briefing(k, backend) or "")) for k in KINDS}
    assert not {k: v for k, v in loud.items() if v}, loud
