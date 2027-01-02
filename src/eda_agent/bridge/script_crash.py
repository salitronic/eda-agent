# SPDX-License-Identifier: Apache-2.0
# Copyright (c) 2026 George Saliba <george.saliba@salitronic.com>
"""Recover from a handler that crashed the bridge script, without a person.

A DelphiScript runtime error in a handler puts up an "Error" box with only
OK. Pressing OK does not end the script: Altium opens the unit at the
failing line and holds the script there, so the loop answers nothing, and
a new loop refuses to start with "Another script executing now". Until
now a person had to press OK, press Ctrl+F3 and start StartMCPServer again.

MEASURED 2026-10-30 (PCB_PlaceArc, a stray comma in its reply): the box
was captioned "Error" with only OK and no readable message, and after OK
the main window's title named the script project, "Altium_API.PrjScr -
Altium Designer", in place of the focused design document.

This does what the person did: a screenshot of the box, OK, a screenshot
of the halted line, then ``eda-agent relaunch --restart``, which stops the
halted script (EditScript:Stop) and starts the loop again while other
sessions' calls wait. The screenshots and a record of the crash go to
``logs/crashes`` in the workspace.

A halt is concluded only when BOTH hold after OK: no reply came, and the
title names the script project. An ordinary Altium error box that the
handler survives is answered with OK and the call goes on waiting.

With no box the title alone does not show a halt: it names the script
project whenever nothing else is open, as just after Altium starts. A
halted script leaves Altium's window answering messages, a handler that is
at work does not, so the window must also answer for WINDOW_ANSWERS_S.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import time
from pathlib import Path
from typing import Callable, Optional

from ..server_log import LOG_DIR

#: The bridge's script project. Its name in the title bar means Altium
#: has opened one of its units at a failing line.
SCRIPT_PROJECT_STEM = "Altium_API"

#: Where crash screenshots and records go, under the workspace.
CRASH_DIR = "crashes"

#: How long a reply may still come after OK before the script is taken
#: as halted. A handler that survived an error box answers within this.
REPLY_AFTER_OK_S = 5.0

#: With no error box, how long Altium's window must go on answering
#: messages before the script is taken as halted rather than at work.
WINDOW_ANSWERS_S = 3.0

#: Ceiling on the restart itself; it measured about 20 s.
RESTART_TIMEOUT_S = 240.0


def is_script_error_dialog(dialog: dict) -> bool:
    """An error box offering nothing but OK, the shape a script error has."""
    captions = {(b.get("caption") or "").replace("&", "").strip().lower()
                for b in dialog.get("buttons") or []}
    return dialog.get("kind") == "error" and captions == {"ok"}


def script_error_dialog(probe: Optional[dict]) -> Optional[dict]:
    """The script error box in a dialog report, or None."""
    if not probe or not probe.get("blocked"):
        return None
    for dialog in probe.get("dialogs") or []:
        if is_script_error_dialog(dialog):
            return dialog
    return None


def title_shows_halt(title: str) -> bool:
    """Whether a main-window title names the bridge's script project."""
    return SCRIPT_PROJECT_STEM.lower() in (title or "").lower()


def window_idle(hwnd: int) -> bool:
    """Whether Altium's window answers, so that no handler holds it."""
    from ..ui import windows

    return windows.answers_messages(hwnd, WINDOW_ANSWERS_S)


def crash_folder(workspace_dir) -> Path:
    folder = Path(workspace_dir) / LOG_DIR / CRASH_DIR
    folder.mkdir(parents=True, exist_ok=True)
    return folder


def _capture(hwnd: int, path: Path) -> str:
    """The PNG's path, or "" when the capture failed. Never raises."""
    try:
        from ..ui import ocr

        if ocr.available() and ocr.capture_png(hwnd, str(path)):
            return str(path)
    except Exception:                                  # noqa: BLE001
        pass
    return ""


def _press_ok(hwnd: int) -> str:
    """Press OK on the box. "" when it closed after OK, else why not.

    A box already gone is NOT "" (2026-10-30): it was recorded as pressed
    while the box, or the one in front of it, stayed on screen until a
    person closed it.
    """
    try:
        from ..ui import windows

        window = windows.capture(hwnd)
        if window is None:
            return "the box was gone before OK could be pressed"
        button = window.find_button("OK")
        if button is None:
            return "the box has no OK button"
        windows.click(button)
        if windows.wait_for_close(hwnd, 3.0):
            return ""
        return "the box stayed open after OK"
    except Exception as exc:                           # noqa: BLE001
        return f"pressing OK failed: {exc}"


def clear_error_boxes(pid: int, folder: Optional[Path] = None,
                      base: str = "") -> dict:
    """Press OK on every script error box Altium has up, and say what else
    blocks it.

    MEASURED 2026-10-30: a recovery that had pressed OK on the crash box
    then sat 80 s in its restart behind a box on screen, until a person
    closed it. A restart cannot stop or start the script past a modal, so
    it clears them as they come rather than waiting out its timeouts.

    Returns ``cleared`` (one entry per box: title, what it said, the
    screenshot and how the press went) and ``blocking`` (the summary of
    what still blocks Altium, "" when nothing does).
    """
    out: dict = {"cleared": [], "blocking": ""}
    try:
        from ..ui import dialog_report

        report = dialog_report.report(pid)
    except Exception:                                  # noqa: BLE001
        return out
    for dialog in report.get("dialogs") or []:
        if not is_script_error_dialog(dialog):
            continue
        hwnd = int(dialog.get("hwnd") or 0)
        shot = ""
        if folder is not None:
            shot = _capture(hwnd, folder / f"{base}_box{len(out['cleared']) + 1}.png")
        out["cleared"].append({
            "title": dialog.get("title"),
            "said": dialog.get("message") or dialog.get("ocr_text") or [],
            "screenshot": shot,
            "pressed": _press_ok(hwnd) or "pressed",
        })
    try:
        after = dialog_report.report(pid)
        if after.get("blocked"):
            out["blocking"] = after.get("summary") or "a dialog is open"
    except Exception:                                  # noqa: BLE001
        pass
    return out


def _main_frame(pid: int):
    try:
        from ..ui import menu

        return menu.frame(pid)
    except Exception:                                  # noqa: BLE001
        return None


#: The script projects the loop last reported open (every ping names them).
_open_projects: list = []


def note_script_projects(paths) -> None:
    """Remember the script projects a ping reported, for a later restart."""
    global _open_projects
    if isinstance(paths, list) and paths:
        _open_projects = [str(p) for p in paths if p]


def running_project() -> Optional[str]:
    """The script project the loop ran from, or None when it is not known.

    A project opened by hand need not be in the folder Altium loads at
    startup. With several open there is no telling which one ran the loop.
    """
    if len(_open_projects) == 1 and Path(_open_projects[0]).is_file():
        return _open_projects[0]
    return None


def restart_loop() -> dict:
    """Stop the halted script and start the loop: ``relaunch --restart``.

    Run as its own process, so the stop file, the maintenance marker that
    keeps other sessions' calls waiting and the wait for the new loop all
    work exactly as they do from a terminal.
    """
    command = [sys.executable, "-m", "eda_agent.server", "relaunch",
               "--restart"]
    project = running_project()
    if project:
        command += ["--prjscr", project]
    try:
        done = subprocess.run(command, capture_output=True, text=True,
                              timeout=RESTART_TIMEOUT_S,
                              creationflags=getattr(subprocess,
                                                    "CREATE_NO_WINDOW", 0))
    except subprocess.TimeoutExpired:
        return {"restarted": False,
                "output": f"the restart took over {RESTART_TIMEOUT_S:.0f}s"}
    except OSError as exc:
        return {"restarted": False, "output": f"could not run it: {exc}"}
    # The command prints its outcome; its logging goes to stderr, which is
    # only worth reading when it failed.
    text = done.stdout if done.returncode == 0 else done.stdout + "\n" + done.stderr
    lines = [line.strip() for line in text.splitlines()
             if line.strip() and " INFO " not in line and "altium_bridge.py" not in line]
    return {"restarted": done.returncode == 0, "output": " ".join(lines[-4:])}


#: Longest a handler is waited on (30 heartbeat windows of 10 s). A
#: progress marker older than this is left behind by a halted handler.
CALL_CEILING_S = 300.0
QUEUE_FRESH_S = 5.0


def another_call_running(workspace_dir) -> bool:
    """Whether some session's call is being served or queued now.

    Altium refreshes queue.json about once a second while sessions take
    turns, and a handler's progress marker exists while it runs. A marker
    older than the longest wait is a halted handler's, so it does not
    count.
    """
    folder = Path(workspace_dir)
    now = time.time()
    try:
        if now - (folder / "queue.json").stat().st_mtime < QUEUE_FRESH_S:
            return True
    except OSError:
        pass
    try:
        return any(now - p.stat().st_mtime < CALL_CEILING_S
                   for p in folder.glob("progress_*.json"))
    except OSError:
        return False


def recover(workspace_dir, pid: int, command: str, request_id: str,
            dialog: Optional[dict], reply_came: Callable[[float], bool],
            force: bool = False,
            on_restarted: Optional[Callable[[], None]] = None) -> dict:
    """Clear a crashed handler and restart the loop.

    With ``on_restarted`` the restart runs in the background and this
    returns as soon as the halt is confirmed; ``on_restarted`` is called
    when the restart is over, however it went. Without it, it returns
    after the restart.

    ``dialog`` is the error box from the dialog report, or None when the
    script halted without one. ``reply_came(seconds)`` waits that long
    for the handler's reply and says whether it came. ``force`` restarts
    even when the title does not show the halt (app_recover_script, asked
    for by someone who has seen it).

    Returns ``halted`` (False: no crash, the call should keep waiting),
    ``screenshots``, ``dialog``, ``title``, ``restart`` and ``record`` (the
    JSON file written for a crash).
    """
    folder = crash_folder(workspace_dir)
    base = f"{time.strftime('%Y%m%d-%H%M%S')}_{command}_{request_id[:8]}"
    shots: list = []
    pressed = ""
    if dialog is not None:
        shot = _capture(int(dialog.get("hwnd") or 0),
                        folder / f"{base}_dialog.png")
        if shot:
            shots.append(shot)
        pressed = _press_ok(int(dialog.get("hwnd") or 0))
        # A box that stayed, or another behind it, is pressed too.
        again = clear_error_boxes(pid, folder, base)
        if reply_came(REPLY_AFTER_OK_S):
            return {"halted": False, "screenshots": shots, "dialog": dialog,
                    "pressed_ok": pressed or "pressed",
                    "more_boxes": again["cleared"]}
    frame = _main_frame(pid)
    title = frame.title if frame is not None else ""
    if not force and not title_shows_halt(title):
        return {"halted": False, "screenshots": shots, "dialog": dialog,
                "title": title}
    if frame is not None:
        # A moment for the editor to scroll to the failing line.
        time.sleep(1.0)
        shot = _capture(frame.hwnd, folder / f"{base}_altium.png")
        if shot:
            shots.append(shot)
    record = folder / f"{base}.json"
    outcome = {
        "halted": True,
        "command": command,
        "request_id": request_id,
        "at": time.strftime("%Y-%m-%d %H:%M:%S"),
        "dialog": dialog,
        "pressed_ok": pressed or ("pressed" if dialog else "no box"),
        "more_boxes": again["cleared"] if dialog is not None else [],
        "title": title,
        "screenshots": shots,
        "record": str(record),
    }

    def run_restart() -> dict:
        started = time.monotonic()
        restart = restart_loop()
        restart["seconds"] = round(time.monotonic() - started, 1)
        outcome["restart"] = restart
        _write_record(record, outcome)
        return restart

    if on_restarted is None:
        run_restart()
        return outcome
    # THE CALLER IS TOLD NOW, NOT AFTER THE RESTART. The restart measured
    # 145 s (2026-10-30), past the client's 120 s, so the crash reached
    # nobody: the call went to the background and the agent saw nothing.
    # Other calls wait for the new loop through the maintenance marker,
    # which on_restarted removes.
    outcome["restart"] = {"in_background": True}
    _write_record(record, outcome)

    def background() -> None:
        try:
            run_restart()
        finally:
            on_restarted()

    import threading
    threading.Thread(target=background, name="eda-agent-restart",
                     daemon=True).start()
    return outcome


#: How long another session's call leaves a script error box to the call
#: that crashed. That call probes for dialogs every half second and claims
#: the recovery marker at once, so a box still up and unclaimed after this
#: has no one left to answer it.
ORPHAN_GRACE_S = 5.0


#: The ids the loop ran while another program kept their request file from
#: being deleted, upper case, each between pipes (Main.pas TakeRequestFile).
TAKEN_FILE = "taken_requests.txt"


def left_undeleted(workspace_dir, request_id: str) -> bool:
    """Whether the loop took this request but could not delete its file."""
    try:
        text = (Path(workspace_dir) / TAKEN_FILE).read_text(
            encoding="utf-8-sig", errors="replace")
    except OSError:
        return False
    return f"|{request_id.upper()}|" in text


def halted_request(workspace_dir) -> str:
    """The id of the request a halted handler left behind, or "".

    The loop writes progress_<id>.json before a handler runs and removes
    it after the reply, so a halted handler leaves one with no request
    (taken) and no response file. The newest such marker is the one.
    """
    folder = Path(workspace_dir)
    best, best_time = "", -1.0
    try:
        markers = list(folder.glob("progress_*.json"))
    except OSError:
        return ""
    for marker in markers:
        rid = marker.stem[len("progress_"):]
        if (folder / f"response_{rid}.json").exists() or (
                (folder / f"request_{rid}.json").exists()
                and not left_undeleted(folder, rid)):
            continue
        try:
            stamp = marker.stat().st_mtime
        except OSError:
            continue
        if stamp > best_time:
            best, best_time = rid, stamp
    return best


def claim_marker(marker: Path, reason: str) -> bool:
    """Create the recovery marker, only if no one else holds it.

    Exclusive, so two sessions that see the same box press OK once.
    """
    try:
        with open(marker, "x", encoding="utf-8") as handle:
            handle.write(json.dumps({"reason": reason, "started": time.time()}))
        return True
    except OSError:
        return False


def recover_orphan(workspace_dir, pid: int, dialog: dict,
                   on_restarted: Callable[[], None]) -> dict:
    """Clear a script error box whose crashed call is no longer waiting.

    With no one left to press OK, every other session's call would fail on
    the box until a person closed it. The crash is recovered exactly as its own caller would have: screenshot,
    OK, a crash record, the loop restarted in the background.
    """
    rid = halted_request(workspace_dir)
    response = Path(workspace_dir) / f"response_{rid}.json" if rid else None

    def reply_came(seconds: float) -> bool:
        if response is None:
            return False
        deadline = time.monotonic() + seconds
        while time.monotonic() < deadline:
            if response.exists():
                return True
            time.sleep(0.1)
        return response.exists()

    return recover(workspace_dir, pid, "an earlier call", rid or "unknown",
                   dialog, reply_came, on_restarted=on_restarted)


def _write_record(record: Path, outcome: dict) -> None:
    try:
        record.write_text(json.dumps(outcome, indent=2, default=str),
                          encoding="utf-8")
    except OSError:
        outcome["record"] = ""


def crash_message(outcome: dict) -> str:
    """What the caller is told: it crashed, what was done, what to check."""
    dialog = outcome.get("dialog") or {}
    said = (dialog.get("message") or dialog.get("ocr_text") or [])
    box = (f"Altium showed {dialog.get('title', 'an error')!r}"
           + (f" saying {said[0]!r}" if said else "") + ". ") if dialog else ""
    restart = outcome.get("restart") or {}
    if restart.get("in_background"):
        after = ("The loop is being restarted now; the next call waits for "
                 "it and then works. ")
    elif restart.get("restarted"):
        after = ("The script was stopped and the loop restarted, so the next "
                 "call works. ")
    else:
        after = ("The script was stopped but the loop did NOT come back ("
                 f"{restart.get('output') or 'no output'}): run `eda-agent "
                 "relaunch --restart`. ")
    shots = outcome.get("screenshots") or []
    return (
        f"THE ALTIUM SCRIPT CRASHED while running {outcome.get('command')}. "
        + box
        + "The handler stopped part way, so part of its change may already "
        "be applied: read the design back before repeating it. "
        + after
        + (f"Screenshots: {', '.join(shots)}. " if shots else "")
        + (f"Record: {outcome.get('record')}. " if outcome.get("record") else "")
        + "This is a bug in eda-agent's Pascal for that command: tell the "
        "user, with the screenshot."
    )


def stale_progress(workspace_dir, request_id: str) -> None:
    """Remove the progress file the halted handler left behind."""
    try:
        os.unlink(Path(workspace_dir) / f"progress_{request_id}.json")
    except OSError:
        pass
