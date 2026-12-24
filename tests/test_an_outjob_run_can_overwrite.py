# SPDX-License-Identifier: Apache-2.0
# Copyright (c) 2026 George Saliba <george.saliba@salitronic.com>
"""An OutJob run answers Altium's overwrite question when told to, and
looks for its files in the folder Altium wrote to."""
from __future__ import annotations

import asyncio
import contextlib
import threading

import pytest

from eda_agent.tools import answering, project
from eda_agent.ui import dialog_answer
from eda_agent.ui.dialog_answer import Pass


def _tools(bridge, monkeypatch):
    monkeypatch.setattr(project, "get_bridge", lambda: bridge)
    tools = {}

    class _Mcp:
        def tool(self, *a, **k):
            def deco(fn):
                tools[fn.__name__] = fn
                return fn
            return deco

    project.register_project_tools(_Mcp())
    return tools


class _Bridge:
    """An OutJob whose output folder is another one once it has run."""

    def __init__(self, before, after, kind="PDF"):
        self.before, self.after, self.ran, self.expected = before, after, False, []

    @contextlib.contextmanager
    def expecting(self, title):
        self.expected.append(title)
        yield

    async def send_command_async(self, command, params=None, timeout=None):
        if command == "project.get_outjob_containers":
            folder = self.after if self.ran else self.before
            return {"outjob_path": "J.OutJob", "containers": [
                {"name": "Files", "output_dir": str(folder), "output_names": ["BOM"]}]}
        if command == "project.run_outjob":
            self.ran = True
            self.after.mkdir(exist_ok=True)
            (self.after / "bom.csv").write_text("x", encoding="utf-8")
            return {"process_issued": True, "outjob_path": "J.OutJob",
                    "output_dir": str(self.before)}
        return {}


def test_the_folder_altium_wrote_to_is_the_one_checked(tmp_path, monkeypatch):
    bridge = _Bridge(tmp_path / "Named", tmp_path / "Outputs")
    out = asyncio.run(_tools(bridge, monkeypatch)["proj_run_outjob"](
        "Files", outjob_path="J.OutJob"))
    assert out["success"] is True and out["files_written"] == 1
    assert out["output_dir"] == str(tmp_path / "Outputs")


@pytest.mark.parametrize("overwrite", [True, False])
def test_the_question_is_answered_only_when_asked_to(tmp_path, monkeypatch, overwrite):
    asked = []

    def carry_on(pid, questions, stop):
        asked.append(questions)
        stop.wait(5)
        return [{"dialog": "Confirm", "pressed": "Yes"}]

    monkeypatch.setattr(answering, "carry_on", carry_on)
    monkeypatch.setattr("eda_agent.preferences.dialogs_auto", lambda: True)
    monkeypatch.setattr("eda_agent.tools.uiauto._altium_pid", lambda: (1, ""))
    bridge = _Bridge(tmp_path / "O", tmp_path / "O")
    out = asyncio.run(_tools(bridge, monkeypatch)["proj_run_outjob"](
        "Files", outjob_path="J.OutJob", overwrite=overwrite))
    assert out["success"] is True
    if overwrite:
        assert asked == [{"Confirm": Pass("Yes", says="already exists")}]
        assert bridge.expected == ["Confirm"]
        assert out["overwrite_answered"][0]["pressed"] == "Yes"
    else:
        assert not asked and not bridge.expected and "overwrite_answered" not in out


def test_another_question_with_the_same_title_is_left_alone(monkeypatch):
    class _Button:
        enabled = True

    class _Dialog:
        def __init__(self, hwnd):
            self.hwnd, self.title = hwnd, "Confirm"

        def find_button(self, caption):
            return _Button()

    said = {1: ["Delete every net?"], 2: ["Board.step already exists.",
                                          "Do you wish to ovenvrite?"]}
    open_now, clicked = [_Dialog(1)], []
    monkeypatch.setattr(dialog_answer.windows, "dialogs", lambda pid: list(open_now))
    monkeypatch.setattr(dialog_answer.windows, "click", clicked.append)
    monkeypatch.setattr("eda_agent.ui.ocr.read_window_rows", lambda hwnd: said[hwnd])
    questions = {"Confirm": Pass("Yes", says="already exists")}

    def ask():
        stop = threading.Event()
        threading.Timer(0.5, stop.set).start()
        return dialog_answer.carry_on(1, questions, stop, poll=0.01)

    assert ask() == [] and not clicked
    open_now[:] = [_Dialog(2)]
    assert len(ask()) == 1 and len(clicked) == 1
