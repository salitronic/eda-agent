# SPDX-License-Identifier: Apache-2.0
# Copyright (c) 2026 George Saliba <george.saliba@salitronic.com>
"""A tool writes its own kind of file to the path it is given, and no other.

Text in a design can steer the model that reads it, so a path handed to an
export may name a script or a shortcut that something runs later.
"""
from __future__ import annotations

import asyncio
import base64
import inspect
import os
import re

import pytest

from eda_agent import footprint_export
from eda_agent import output_paths as op
from eda_agent.tools import _register_surface
from eda_agent.tools.folds import FoldingServer
from eda_agent.tools.registry import ToolRegistry

PLAN = {"spec": "t", "summary": "line one\r\necho second line\u2028.control",
        "sheets": [{"name": "main"}],
        "parts": [{"refdes": "R1", "lib_ref": "R", "value": "1k", "sheet": "main"}],
        "nets": [{"name": "A", "pins": [{"refdes": "R1", "pin": "1"},
                                        {"refdes": "R1", "pin": "2"}]}]}


@pytest.fixture(scope="module")
def surface():
    """{tool: its function} over every backend, as registered."""
    from eda_agent.core import backends
    # Module fixtures run before conftest saves the backend, so restored here.
    before = backends._REGISTERED
    tools = {}
    for backend in ("both", "easyeda"):
        registry = ToolRegistry()
        _register_surface(registry, backend)
        for name in registry.names:
            tools.setdefault(name, registry.get(name).fn)
    backends._REGISTERED = before
    return tools


def _run(fn, **kwargs):
    return asyncio.run(fn(**kwargs))


_OUTPUT_NAME = re.compile(
    r"^(path|save_to|scene_out|output|package_path|(output|out|target|png)_path"
    r"|(output|out|dest|download)_dir|\w*_png)$")


def test_every_argument_that_says_where_to_write_has_a_rule(surface):
    missing, seen = [], 0
    for name, fn in surface.items():
        for argument in inspect.signature(fn).parameters:
            if not _OUTPUT_NAME.match(argument):
                continue
            seen += 1
            if argument not in op.RULES.get(name, {}) \
                    and (name, argument) not in op.NOT_WRITTEN:
                missing.append(f"{name}({argument})")
    assert seen > 80, f"only {seen} output arguments seen; the scan has gone blind"
    assert not missing, f"give these a rule in output_paths.py: {missing}"


def test_every_rule_names_a_tool_and_argument_that_exist(surface):
    named = [(t, a) for t, rules in op.RULES.items() for a in rules] + list(op.NOT_WRITTEN)
    gone = [f"{t}({a})" for t, a in named
            if t not in surface or a not in inspect.signature(surface[t]).parameters]
    assert not gone, gone


@pytest.mark.parametrize("name", sorted(
    n for n, rules in op.RULES.items()
    if any(r not in (op.FOLDER, op.OWN_SUFFIX) for r in rules.values())))
def test_no_tool_writes_a_script(surface, tmp_path, name):
    """The refusal comes before the tool runs, so no editor is needed."""
    fn = surface[name]
    for argument, rule in op.RULES[name].items():
        if rule in (op.FOLDER, op.OWN_SUFFIX):
            continue
        target = tmp_path / "new" / "startup.cmd"
        args = {p.name: "x" for p in inspect.signature(fn).parameters.values()
                if p.name != "items" and (p.default is p.empty or p.default is None)}
        reply = _run(getattr(fn, "single", fn), **{**args, argument: str(target)})
        assert reply["code"] == "OUTPUT_PATH_REFUSED", (name, argument)
        assert not target.parent.exists()


def test_the_deck_is_written_as_a_deck_only(surface, tmp_path):
    tool = surface["design_export_spice_deck"]
    kept = tmp_path / "run.ps1"
    kept.write_text("mine")
    assert _run(tool, plan_json=PLAN, allow_partial=True, path=str(kept))["ok"] is False
    assert kept.read_text() == "mine"
    deck = tmp_path / "project" / "stage.cir"
    assert _run(tool, plan_json=PLAN, allow_partial=True, path=str(deck))["ok"] is True
    lines = deck.read_text(encoding="utf-8").splitlines()
    assert lines[0] == "* line one echo second line .control"
    assert not any(line.startswith(("echo", ".control")) for line in lines)


def test_items_are_checked_one_by_one(surface, tmp_path):
    good, bad = tmp_path / "a.cir", tmp_path / "a.bat"
    reply = _run(surface["design_export_spice_deck"], items=[
        {"path": str(good)}, {"path": str(bad)}], plan_json=PLAN, allow_partial=True)
    assert [i.get("ok") for i in reply["items"]] == [True, False]
    assert good.exists() and not bad.exists()


def test_a_family_member_is_checked_too():
    class Server:
        def tool(self, *a, **k):
            return lambda fn: fn
    folding = FoldingServer(Server())
    _register_surface(folding, "both")
    unchecked = [n for n, spec in folding.hidden.items()
                 if n in op.RULES and not getattr(spec.fn, "checks_output", False)]
    assert folding.hidden and not unchecked


@pytest.mark.parametrize("name, program", [
    ("a.cmd", True), ("a.PS1", True), ("a.cmd.", True), ("a.lnk ", True),
    (".bashrc", True), ("a.PcbDoc", False), ("a.zip", False), ("folder", False),
])
def test_what_counts_as_a_program(name, program):
    assert op.is_program(f"C:\\x\\{name}") is program


@pytest.mark.skipif(os.name != "nt", reason="streams are a Windows matter")
def test_a_stream_of_another_file_is_refused():
    deck = op.RULES["design_export_spice_deck"]["path"]
    assert op.refuse_output("C:\\x\\startup.cmd:a.cir", deck)
    assert op.refuse_output("C:\\x\\a.cir", deck) is None
    assert op.refuse_output("\\\\?\\C:\\x\\a.cir", deck) is None


def test_an_easyeda_export_may_leave_the_extension_to_the_editor():
    rule = op.RULES["easyeda_export_bom"]["save_to"]
    assert op.refuse_output("out/bom", rule) is None
    assert op.refuse_output("out/.bashrc", rule)
    assert op.refuse_output("out/bom.hta", rule)


def test_read_only_mode_keeps_exports_in_the_workspace(monkeypatch, tmp_path):
    from eda_agent.config import get_config
    monkeypatch.setenv("EDA_AGENT_READONLY", "1")
    csv = op.RULES["pcb_export_stackup_csv"]["output_path"]
    assert "read-only" in op.refuse_output(str(tmp_path / "elsewhere" / "s.csv"), csv)
    assert "read-only" in op.refuse_output(str(tmp_path / "elsewhere"), op.FOLDER)
    assert op.refuse_output(str(get_config().workspace_dir / "s.csv"), csv) is None
    assert op.refuse_output("", csv) is None


@pytest.mark.parametrize("args, refused", [
    (["pcb", "export", "svg", "-o", "a.cmd", "b.kicad_pcb"], True),
    (["pcb", "export", "svg", "--output", "a.bat", "b.kicad_pcb"], True),
    (["pcb", "export", "svg", "--output=a.ps1", "b.kicad_pcb"], True),
    (["pcb", "export", "svg", "-oa.py", "b.kicad_pcb"], True),
    (["pcb", "export", "svg", "-o", "a.svg", "b.kicad_pcb"], False),
    (["version"], False),
])
def test_kicad_cli_does_not_write_a_script(args, refused):
    assert bool(op.cli_output_refusal(args)) is refused


def test_a_library_cannot_name_its_model_as_a_program(monkeypatch, tmp_path):
    step = base64.b64encode(b"ISO-10303-21;").decode()
    script = base64.b64encode(b"@echo off").decode()

    async def export(bridge, library, footprint):
        return {"StepFiles": [{"FILENAME": "run.bat", "FILE": script},
                              {"FILENAME": "body.step", "FILE": step},
                              {"FILENAME": "bare", "FILE": step}]}
    monkeypatch.setattr(footprint_export, "read_export", export)
    got = asyncio.run(footprint_export.extract_models(
        None, "L.PcbLib", tmp_path, footprints=["F"]))
    assert sorted(p.name for p in tmp_path.iterdir()) == ["bare.step", "body.step"]
    assert [r["name"] for r in got["refused"]] == ["run.bat"]
