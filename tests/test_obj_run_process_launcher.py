# SPDX-License-Identifier: Apache-2.0
# Copyright (c) 2026 George Saliba <george.saliba@salitronic.com>
# Copyright (c) 2026 Vincent Himpe <vincent.himpe@gmail.com>
"""obj_run_process can send its process through Altium's command launcher.

``launcher=True`` sends ``generic.launch_command``, which runs the process
with Client.CommandLauncher.LaunchCommand in the context of the view in
front, the parameters as one text, the call Altium documents for a redraw.
The process policy (no scripting system, the autorouter only when the user
allowed it) is the tool's, so it holds for both routes; and a launched
process can change the design, so the command is no read in read-only mode.
"""
from __future__ import annotations

import asyncio
import os
import re
import shutil
import subprocess
from pathlib import Path

import pytest

from eda_agent import safety
from eda_agent.tools import generic

from tests.pascal_source import load

SCRIPTS = Path(__file__).resolve().parents[1] / "scripts" / "altium"
_GENERIC = SCRIPTS / "Generic.pas"


def _tools(monkeypatch, sent):
    monkeypatch.setattr(generic, "get_bridge", lambda: _Bridge(sent))
    tools = {}

    class _Mcp:
        def tool(self, *a, **k):
            def deco(fn):
                tools[fn.__name__] = fn
                return fn
            return deco

    generic.register_generic_tools(_Mcp())
    return tools


class _Bridge:
    def __init__(self, sent):
        self.sent = sent

    async def send_command_async(self, command, params=None, timeout=None):
        self.sent.append((command, params))
        return {"dispatched": True}


def _quiet_hints(monkeypatch):
    """The undeclared-name hint reads the Altium install; none here."""
    from eda_agent.ui import altium_processes
    monkeypatch.setattr(altium_processes, "unlisted", lambda *a, **k: None)


def test_the_default_route_is_unchanged(monkeypatch):
    _quiet_hints(monkeypatch)
    sent = []
    tools = _tools(monkeypatch, sent)
    asyncio.run(tools["obj_run_process"]("PCB:Zoom", "Action=Redraw"))
    assert sent == [("generic.run_process", {"process": "PCB:Zoom",
                                             "params": "Action=Redraw"})]


def test_launcher_sends_the_launch_command(monkeypatch):
    _quiet_hints(monkeypatch)
    sent = []
    tools = _tools(monkeypatch, sent)
    out = asyncio.run(tools["obj_run_process"]("PCB:Zoom", "Action=Redraw",
                                               launcher=True))
    assert sent == [("generic.launch_command", {"command": "PCB:Zoom",
                                                "parameters": "Action=Redraw"})]
    assert out["success"] and out["dispatched"]


def test_the_scripting_system_is_refused_on_either_route(monkeypatch):
    _quiet_hints(monkeypatch)
    sent = []
    tools = _tools(monkeypatch, sent)
    for launcher in (False, True):
        out = asyncio.run(tools["obj_run_process"](
            "ScriptingSystem:RunScriptText", "Text=x", launcher=launcher))
        assert out["error"] == "REFUSED_BY_POLICY", launcher
    assert sent == []


def test_the_autorouter_is_refused_on_either_route(monkeypatch):
    _quiet_hints(monkeypatch)
    from eda_agent import preferences
    monkeypatch.setattr(preferences, "altium_autorouter_allowed", lambda: False)
    sent = []
    tools = _tools(monkeypatch, sent)
    for launcher in (False, True):
        out = asyncio.run(tools["obj_run_process"]("PCB:AutoRoute", "",
                                                   launcher=launcher))
        assert out["error"] == "AUTOROUTER_NOT_ALLOWED", launcher
    assert sent == []


def test_a_launched_process_is_no_read():
    """It can change the design: refused in read-only mode, as run_process is."""
    assert not safety.command_is_read_only("generic.launch_command")
    assert not safety.command_only_looks("generic.launch_command")


# ---------------------------------------------------------- the Pascal ---

def _fn(name):
    return load(_GENERIC)[name]


def test_the_command_is_routed():
    assert "'launch_command':   Result := Gen_LaunchCommand(Params, RequestId);" in \
        _GENERIC.read_text(encoding="utf-8")


def test_launcher_and_view_go_through_typed_locals():
    """Chain nothing: Client.CommandLauncher.LaunchCommand(...) in one
    expression is the shape that stops a script."""
    body = _fn("Gen_LaunchCommand")
    assert re.search(r"Launcher\s*:\s*ICommandLauncher;", body)
    assert re.search(r"View\s*:\s*IServerDocumentView;", body)
    assert "Try Launcher := Client.CommandLauncher; Except Launcher := Nil; End;" in body
    assert "Try View := Client.CurrentView; Except View := Nil; End;" in body
    assert "Client.CommandLauncher.LaunchCommand" not in body
    assert "Launcher.LaunchCommand(CommandName, CommandParams, MaxSize, View);" in body


def test_the_launcher_is_checked_before_it_is_used():
    body = _fn("Gen_LaunchCommand")
    nil = body.index("If Launcher = Nil Then")
    assert body.index("'NO_LAUNCHER'", nil) > nil
    assert nil < body.index("Launcher.LaunchCommand(")
    name = body.index("If CommandName = '' Then")
    assert name < body.index("Launcher.LaunchCommand(")


def test_the_reply_is_a_dispatch_not_a_success():
    body = _fn("Gen_LaunchCommand")
    assert '"dispatched":true' in body
    assert '"success":true' not in body
    assert "MaxSize := LaunchParamSize(CommandParams);" in body


def _routine(name: str) -> str:
    code = _GENERIC.read_text(encoding="utf-8", errors="replace")
    start = re.search(rf"(?m)^Function {name}\b", code)
    assert start, f"missing {name}"
    end = re.search(r"(?m)^End;", code[start.start():])
    body = code[start.start():start.start() + end.end()]
    return re.sub(r"'(?:''|[^'])*'|\{[^}]*\}|//[^\n]*",
                  lambda m: m[0] if m[0].startswith("'") else " ", body, flags=re.S)


def test_the_parameter_size_is_255_or_the_text_and_its_end(tmp_path):
    fpc = shutil.which("fpc")
    if not fpc:
        pytest.skip("Free Pascal Compiler (fpc) is not installed or not on PATH")
    lengths = [0, 13, 253, 254, 255, 256, 1000]
    program = "\n".join([
        "program launchsize;", "{$mode delphi}", "uses SysUtils;",
        _routine("LaunchParamSize"),
        "begin",
        *[f"  WriteLn(LaunchParamSize(StringOfChar('a', {n})));" for n in lengths],
        "end.",
    ])
    path = tmp_path / "launchsize.pas"
    path.write_text(program, encoding="utf-8")
    built = subprocess.run([fpc, str(path)], cwd=tmp_path, capture_output=True, text=True)
    assert built.returncode == 0, built.stdout + built.stderr
    exe = tmp_path / ("launchsize.exe" if os.name == "nt" else "launchsize")
    out = subprocess.run([str(exe)], capture_output=True, text=True).stdout.split()
    assert [int(v) for v in out] == [max(255, n + 1) for n in lengths]
