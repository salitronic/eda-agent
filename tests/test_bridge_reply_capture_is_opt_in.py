# SPDX-License-Identifier: Apache-2.0
# Copyright (c) 2026 George Saliba <george.saliba@salitronic.com>
"""With EDA_AGENT_REPLY_DIR naming a folder, every bridge reply is written
there whole, with its command and parameters; activity.log keeps only the
first 200 characters. Without it nothing is written."""
from __future__ import annotations

import asyncio
import json

from eda_agent.bridge import altium_bridge
from eda_agent.bridge.altium_bridge import REPLY_DIR_ENV, AltiumBridge

_BIG = {"components": [{"designator": f"R{i}", "x": i} for i in range(200)]}


def _bridge(monkeypatch):
    b = object.__new__(AltiumBridge)
    monkeypatch.setattr(b, "is_altium_running", lambda: True, raising=False)
    monkeypatch.setattr(b, "_ensure_keepalive", lambda: None, raising=False)
    monkeypatch.setattr(b, "_execute_command", lambda c, p, t: _BIG, raising=False)

    class _Cfg:
        poll_timeout = 1.0
        workspace_dir = None
    monkeypatch.setattr(b, "config", _Cfg(), raising=False)
    monkeypatch.setattr(altium_bridge, "_trace_log", lambda *a: None)
    return b


def _captured(folder):
    return [json.loads(p.read_text(encoding="utf-8")) for p in sorted(folder.glob("*.json"))]


def test_each_path_writes_the_whole_reply(monkeypatch, tmp_path):
    monkeypatch.setenv(REPLY_DIR_ENV, str(tmp_path / "replies"))
    b = _bridge(monkeypatch)
    assert b.send_command("pcb.get_components", {"body_heights": "max"}) == _BIG
    assert asyncio.run(b.send_command_direct("pcb.get_components", {})) == _BIG
    got = _captured(tmp_path / "replies")
    assert [g["command"] for g in got] == ["pcb.get_components"] * 2
    assert got[0]["params"] == {"body_heights": "max"}
    assert got[0]["reply"] == _BIG and len(json.dumps(got[0]["reply"])) > 200


def test_nothing_is_written_without_the_variable(monkeypatch, tmp_path):
    monkeypatch.delenv(REPLY_DIR_ENV, raising=False)
    monkeypatch.chdir(tmp_path)
    b = _bridge(monkeypatch)
    b.send_command("pcb.get_components", {})
    assert list(tmp_path.rglob("*.json")) == []


def test_an_unwritable_folder_does_not_fail_the_call(monkeypatch, tmp_path):
    blocker = tmp_path / "file"
    blocker.write_text("x", encoding="utf-8")
    monkeypatch.setenv(REPLY_DIR_ENV, str(blocker / "sub"))
    assert _bridge(monkeypatch).send_command("pcb.get_components", {}) == _BIG
