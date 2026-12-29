# SPDX-License-Identifier: Apache-2.0
# Copyright (c) 2026 George Saliba <george.saliba@salitronic.com>
"""proj_save answered success: true beside writes_failed: 1, so a sheet
Altium declined to save passed for saved."""

from __future__ import annotations

import asyncio

import pytest

from eda_agent.tools import project as project_module

_SAVED = {"success": True, "project_path": r"C:\work\Board.PrjPcb",
          "project_file_saved": True}


@pytest.fixture
def save(monkeypatch):
    tools = {}

    class _Capture:
        def tool(self, *a, **k):
            def deco(fn):
                tools[fn.__name__] = fn
                return fn
            return deco

    project_module.register_project_tools(_Capture())

    def run(reply):
        class _Bridge:
            async def send_command_async(self, command, params=None, **kw):
                assert command == "project.save"
                return reply

        monkeypatch.setattr(project_module, "get_bridge", lambda: _Bridge())
        return asyncio.run(tools["proj_save"]())

    return run


def test_a_declined_document_makes_the_save_a_failure_that_names_it(save):
    out = save({**_SAVED, "writes_failed": 1,
                "writes_failed_at": ["save:Main.SchDoc"]})
    assert out["success"] is False
    assert "Main.SchDoc" in out["reason"]
    assert out["project_file_saved"] is True, "what was saved is still said"


def test_a_save_with_nothing_declined_is_passed_on_unchanged(save):
    assert save(dict(_SAVED)) == _SAVED


def test_a_read_only_file_is_called_that_and_not_a_running_command(save):
    out = save({**_SAVED, "writes_failed": 1, "writes_failed_at": ["save:Main.SchDoc"],
                "read_only_not_saved": [r"C:\work\Main.SchDoc"], "read_only_unsaved": 1})
    assert out["success"] is False and "read-only" in out["reason"]
    assert "app_exit_active_command" not in out["reason"]


def test_a_project_file_that_was_not_written_is_a_failure(save):
    out = save({**_SAVED, "project_file_saved": False})
    assert out["success"] is False and "project file" in out["reason"]
    # Read-only and without edits: there was nothing to write.
    clean = {**_SAVED, "project_file_saved": False, "read_only_unsaved": 0,
             "read_only_not_saved": [r"C:\work\Board.PrjPcb"]}
    assert save(dict(clean)) == clean


def test_more_failures_than_names_are_counted(save):
    out = save({**_SAVED, "writes_failed": 10,
                "writes_failed_at": [f"save:S{i}.SchDoc" for i in range(8)]})
    assert "and 2 more" in out["reason"]
