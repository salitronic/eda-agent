# SPDX-License-Identifier: Apache-2.0
# Copyright (c) 2026 George Saliba <george.saliba@salitronic.com>
# Copyright (c) 2026 eda-agent contributors
"""The first IPC command starts only the intended, idle Altium process."""

from concurrent.futures import ThreadPoolExecutor
import sys
from types import SimpleNamespace

import pytest

from eda_agent import cli
from eda_agent.bridge import altium_startup, process_manager, script_crash
from eda_agent.bridge.altium_bridge import AltiumBridge
from eda_agent.bridge.exceptions import AltiumCommandError
from eda_agent.ui import windows


pytestmark = pytest.mark.skipif(sys.platform != "win32",
                                reason="automatic startup uses Windows Altium")


@pytest.fixture
def cold(tmp_path, monkeypatch):
    project = tmp_path / "Altium_API.PrjScr"
    project.write_text("[Design]", encoding="utf-8")
    exe = tmp_path / "X2.exe"
    exe.touch()
    process = process_manager.AltiumProcessInfo(pid=549001, name=exe.name, exe_path=str(exe))
    state = SimpleNamespace(launched=[], running=False, checks_until_ready=0,
                            blocked=False, events=[])

    def form_owners(*_):
        if state.launched or state.running:
            return {process.pid}
        return set()

    def session_start(_):
        if not state.launched:
            return b"previous_session"
        if state.checks_until_ready:
            state.checks_until_ready -= 1
            return b"previous_session"
        return b"new_session"

    manager = SimpleNamespace(
        STATUS_FORM_TITLE="EDA Agent MCP",
        _window_owner_pids=form_owners,
        select_altium_process=lambda: process_manager.AltiumSelection(
            process, [process], "only_candidate"),
    )
    monkeypatch.setattr(windows, "visible_main_frames", lambda _: [123])
    monkeypatch.setattr(windows, "is_blocked", lambda _: state.blocked)
    monkeypatch.setattr(script_crash, "another_call_running", lambda _: False)
    monkeypatch.setattr(cli, "registered_script_projects", lambda: [])
    monkeypatch.setattr(altium_startup, "_last_session_start", session_start)
    monkeypatch.setattr(cli, "_reshow_hidden_frames", lambda *_: [])
    monkeypatch.setattr(altium_startup.subprocess, "Popen",
                        lambda command, **_: state.launched.append(command) or object())

    def execute(command, params, timeout):
        assert command == "application.ping" and params == {}
        assert state.checks_until_ready == 0
        assert state.events == ["prepare_workspace"]
        assert state.launched == [cli.relaunch_command(str(exe), str(project))]
        state.events.append("ping")
        state.running = True
        return {"pong": True}

    state.project = project
    state.bridge = SimpleNamespace(
        process_manager=manager, config=SimpleNamespace(workspace_dir=tmp_path),
        ensure_workspace=lambda: state.events.append("prepare_workspace"),
        _execute_command=execute,
    )
    return state


def test_two_clients_only_start_once(cold):
    with ThreadPoolExecutor(max_workers=2) as pool:
        tasks = [pool.submit(altium_startup.ensure_started, cold.bridge, cold.project)
                 for _ in range(2)]
        for result in tasks:
            result.result(timeout=10)
    assert cold.events == ["prepare_workspace", "ping"]
    assert len(cold.launched) == 1


def test_startup_waits_for_a_new_session_before_ping(cold):
    cold.checks_until_ready = 2
    altium_startup.ensure_started(cold.bridge, cold.project)
    assert cold.events == ["prepare_workspace", "ping"]


def test_existing_bridge_is_reused(cold):
    cold.running = True
    altium_startup.ensure_started(cold.bridge, cold.project)
    assert cold.launched == cold.events == []


def test_blocked_window_is_left_to_its_current_operation(cold):
    cold.blocked = True
    with pytest.raises(AltiumCommandError) as error:
        altium_startup.ensure_started(cold.bridge, cold.project)
    assert error.value.code == "ALTIUM_START_BLOCKED"
    assert cold.launched == []


def test_ambiguous_altium_is_never_chosen(cold):
    cold.bridge.process_manager.select_altium_process = lambda: process_manager.AltiumSelection(
        None, [], "ambiguous", "Two Altium windows are open.")
    with pytest.raises(AltiumCommandError, match="Two Altium windows"):
        altium_startup.ensure_started(cold.bridge, cold.project)
    assert cold.launched == []


def test_another_registered_copy_is_not_started(cold, monkeypatch):
    installed = cold.project.parent / "other" / "Altium_API.PrjScr"
    monkeypatch.setattr(cli, "registered_script_projects",
                        lambda: [{"path": str(installed), "exists": True}])
    with pytest.raises(AltiumCommandError) as error:
        altium_startup.ensure_started(cold.bridge, cold.project)
    assert error.value.code == "ALTIUM_SCRIPT_PROJECT_CONFLICT"
    assert cold.launched == []


def test_only_work_requests_bootstrap_before_publish(monkeypatch):
    bridge = AltiumBridge()
    seen = []
    monkeypatch.setattr(bridge, "_start_configured_bridge", lambda: seen.append("startup"))
    monkeypatch.setattr(bridge, "_publish_request", lambda request: seen.append(request.command))

    def stop_after_publish(*_):
        raise RuntimeError("fixture stops after publishing")

    monkeypatch.setattr(bridge, "_poll_response", stop_after_publish)

    for name in ("application.ping", "application.stop_server", "application.get_open_documents"):
        with pytest.raises(RuntimeError, match="fixture stops"):
            bridge._execute_command(name, {}, 0.1)
    assert seen == ["application.ping", "application.stop_server",
                    "startup", "application.get_open_documents"]
