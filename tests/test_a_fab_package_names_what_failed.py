# SPDX-License-Identifier: Apache-2.0
# Copyright (c) 2026 George Saliba <george.saliba@salitronic.com>
"""A fabrication package is ok when every container wrote its files.

It was ok when ANY file was written: a package with a BOM and no drill file
read as complete, and so did one whose drill report said holes were left
out. In a folder the containers share, one that wrote nothing was credited
with the files the container before it had just written.
"""
from __future__ import annotations

import asyncio
from pathlib import Path

import pytest

from eda_agent.tools import project as project_tools

TOOLS = ("proj_generate_fab_package", "proj_run_outjob_all")


class _Bridge:
    def __init__(self, folder, writes, containers=None, says=None):
        self.folder, self.writes = folder, writes
        self.says = says or {}
        self.containers = containers or [{"name": n} for n in writes]

    async def send_command_async(self, command, params=None, timeout=None):
        if command == "project.get_outjob_containers":
            return {"containers": self.containers}
        name = params["container_name"]
        self.folder.mkdir(exist_ok=True)
        for file, text in self.writes.get(name, {}).items():
            Path(self.folder, file).write_text(text, encoding="utf-8")
        return {"process_issued": True, "container_name": name,
                "output_dir": str(self.folder), **self.says.get(name, {})}


@pytest.fixture(params=TOOLS)
def run(request, monkeypatch):
    def go(bridge):
        monkeypatch.setattr(project_tools, "get_bridge", lambda: bridge)
        tools = {}

        class _Mcp:
            def tool(self, *a, **k):
                return lambda fn: tools.setdefault(fn.__name__, fn)

        project_tools.register_project_tools(_Mcp())
        return asyncio.run(tools[request.param]())
    return go


def _ok(out):
    return {r["container"]: r["ok"] for r in out["results"]}


def test_every_container_wrote_its_own_file(run, tmp_path):
    out = run(_Bridge(tmp_path / "out", {"Gerber": {"b.GTL": "g"}, "Drill": {"b.TXT": "d"}}))
    assert out["ok"] is True and out["reason"] == ""
    assert [r["files_written"] for r in out["results"]] == [1, 1]


def test_a_container_that_wrote_nothing_is_not_given_the_last_ones_files(run, tmp_path):
    out = run(_Bridge(tmp_path / "out", {"Gerber": {"b.GTL": "g"}, "Drill": {}}))
    assert _ok(out) == {"Gerber": True, "Drill": False}
    assert out["ok"] is False and "Drill" in out["reason"] and "Gerber" not in out["reason"]


def test_a_file_written_again_belongs_to_the_later_container_too(run, tmp_path):
    out = run(_Bridge(tmp_path / "out", {"A": {"Status Report.Txt": "a"}, "B": {"Status Report.Txt": "a, b"}}))
    assert _ok(out) == {"A": True, "B": True} and out["ok"] is True


def test_a_drill_report_with_lost_holes_fails_the_package(run, tmp_path):
    out = run(_Bridge(tmp_path / "out", {
        "Gerber": {"b.GTL": "g"}, "Drill": {"b.DRR": "Two holes at same point : 279", "b.TXT": "d"}}))
    assert out["ok"] is False and "holes share a point" in out["reason"]


def test_a_print_job_and_an_empty_container_write_no_file_by_design(run, tmp_path):
    out = run(_Bridge(tmp_path / "out", {"BOM": {"b.csv": "g"}}, [
        {"name": "Print Job", "type": "Printer", "outputs": ["Schematic Print"]},
        {"name": "Spare", "type": "GeneratedFiles", "outputs": []},
        {"name": "BOM", "type": "GeneratedFiles", "outputs": ["BOM_PartType"]}]))
    assert _ok(out) == {"Print Job": False, "Spare": False, "BOM": True}
    assert out["ok"] is True and out["reason"] == ""
    assert out["containers_without_outputs"] == ["Spare"]


@pytest.mark.parametrize("says, word", [
    ({"run_raised": True}, "raised an error"), ({"dialog": "Drill Drawing"}, "dialog")])
def test_a_run_altium_stopped_in_is_not_a_complete_package(run, tmp_path, says, word):
    out = run(_Bridge(tmp_path / "out", {"Gerber": {"b.GTL": "g"}, "Drill": {"b.TXT": "d"}},
                      says={"Drill": says}))
    assert _ok(out) == {"Gerber": True, "Drill": True}
    assert out["ok"] is False and "Drill" in out["reason"] and word in out["reason"]


def test_a_step_that_was_asked_for_and_not_written_fails_the_package(monkeypatch, tmp_path):
    bridge = _Bridge(tmp_path / "out", {"Gerber": {"b.GTL": "g"}})
    send = bridge.send_command_async

    async def no_board(command, params=None, timeout=None):
        if command == "application.get_active_document":
            return {}
        return await send(command, params, timeout)

    bridge.send_command_async = no_board
    monkeypatch.setattr(project_tools, "get_bridge", lambda: bridge)
    tools = {}

    class _Mcp:
        def tool(self, *a, **k):
            return lambda fn: tools.setdefault(fn.__name__, fn)

    project_tools.register_project_tools(_Mcp())
    out = asyncio.run(tools["proj_generate_fab_package"](include_step=True))
    assert out["ok"] is False and "STEP: no board in front" in out["reason"]
