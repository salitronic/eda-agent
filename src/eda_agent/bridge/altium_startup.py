# SPDX-License-Identifier: Apache-2.0
# Copyright (c) 2026 George Saliba <george.saliba@salitronic.com>
# Copyright (c) 2026 eda-agent contributors
"""On-demand startup of the polling script in an already open Altium."""

from pathlib import Path
import subprocess
import threading
import time

from .exceptions import AltiumCommandError, AltiumTimeoutError
from ..noconsole import no_window


STARTUP_SECONDS = 25


def _last_session_start(workspace: Path) -> bytes | None:
    try:
        with (workspace / "activity.log").open("rb") as log:
            end = log.seek(0, 2)
            log.seek(max(0, end - 8192))
            return next((line for line in reversed(log.read().splitlines())
                         if b",_session_start," in line), None)
    except OSError:
        return None


def ensure_started(bridge, project: Path) -> None:
    import win32event

    from .altium_bridge import _CALL, maintenance_in_progress
    from .script_crash import another_call_running
    from ..cli import registered_script_projects, relaunch_command, _reshow_hidden_frames
    from ..ui import windows

    manager = bridge.process_manager
    owners = manager._window_owner_pids(manager.STATUS_FORM_TITLE)
    if owners:
        return
    selection = manager.select_altium_process()
    if owners is None or selection.process is None or len(selection.candidates) != 1:
        raise AltiumCommandError(
            selection.reason or "Open one visible Altium Designer window to start the bridge.",
            code="ALTIUM_START_TARGET_UNAVAILABLE")
    pid = selection.process.pid
    project = project.resolve()
    if project.suffix.casefold() != ".prjscr" or not project.is_file():
        raise AltiumCommandError(
            "Set EDA_AGENT_ALTIUM_SCRIPT_PROJECT to the installed Altium_API.PrjScr.",
            code="ALTIUM_SCRIPT_PROJECT_MISSING")
    if not selection.process.exe_path or not Path(selection.process.exe_path).is_file():
        raise AltiumCommandError(
            "The running Altium executable could not be identified.",
            code="ALTIUM_START_TARGET_UNAVAILABLE")
    registered = {Path(entry["path"]).resolve() for entry in registered_script_projects()
                  if entry["exists"]}
    if registered and project not in registered:
        raise AltiumCommandError(
            "Altium has another EDA Agent script project registered. Install this "
            "version in the registered directory, or replace the old Global Projects entry.",
            code="ALTIUM_SCRIPT_PROJECT_CONFLICT",
            details={"configured_project": str(project),
                     "registered_projects": sorted(map(str, registered))})

    # One startup per Altium process, even when two MCP servers share it.
    mutex = win32event.CreateMutex(None, False, f"Local\\EDAAgentStartup-{pid}")
    acquired = False
    try:
        result = win32event.WaitForSingleObject(mutex, (STARTUP_SECONDS + 5) * 1000)
        acquired = result in (win32event.WAIT_OBJECT_0, win32event.WAIT_ABANDONED)
        if not acquired:
            raise AltiumCommandError("The bridge is still starting. Retry app_attach.",
                                     code="ALTIUM_START_IN_PROGRESS")
        if manager._window_owner_pids(manager.STATUS_FORM_TITLE):
            return
        workspace = bridge.config.workspace_dir
        if maintenance_in_progress(workspace):
            return
        if another_call_running(workspace):
            raise AltiumCommandError("Another Altium call is still running. Wait for it to finish.",
                                     code="ALTIUM_START_IN_PROGRESS")
        frames = windows.visible_main_frames(pid)
        if not frames or windows.is_blocked(pid):
            raise AltiumCommandError(
                "Finish the open Altium dialog or wait for its main window, then retry app_attach.",
                code="ALTIUM_START_BLOCKED")

        # The new script reads the workspace pointer when it starts.
        bridge.ensure_workspace()
        previous_start = _last_session_start(workspace)
        try:
            launcher = subprocess.Popen(
                relaunch_command(selection.process.exe_path, str(project)),
                close_fds=True, **no_window())
        except OSError as exc:
            raise AltiumCommandError(f"Altium could not start the bridge: {exc}",
                                     code="ALTIUM_START_FAILED") from exc
        threading.Thread(target=_reshow_hidden_frames, args=(launcher, frames),
                         name="altium-startup-window", daemon=True).start()

        # The window can appear before the new script is ready.
        # StartMCPPump records its session only after purging old requests.
        deadline = time.monotonic() + STARTUP_SECONDS
        while True:
            ready = _last_session_start(workspace)
            if ready is not None and ready != previous_start:
                break
            if time.monotonic() >= deadline:
                raise AltiumCommandError(
                    "The bridge did not become ready. Use app_list_open_dialogs "
                    "to check Altium for a startup error.",
                    code="ALTIUM_START_FAILED")
            time.sleep(0.1)
        _CALL.startup_probe = True
        try:
            info = bridge._execute_command("application.ping", {}, 5.0)
        except AltiumTimeoutError as exc:
            raise AltiumCommandError(
                "The Altium bridge did not answer after starting. "
                "Use app_get_report and app_list_open_dialogs to check it.",
                code="ALTIUM_START_FAILED", details=exc.details) from exc
        finally:
            _CALL.startup_probe = False
        if not (info == "pong" or isinstance(info, dict) and info.get("pong")):
            raise AltiumCommandError("The Altium bridge did not return a startup ping.",
                                     code="ALTIUM_START_FAILED")
    finally:
        if acquired:
            win32event.ReleaseMutex(mutex)
        mutex.Close()
