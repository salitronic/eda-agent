# SPDX-License-Identifier: Apache-2.0
# Copyright (c) 2026 George Saliba <george.saliba@salitronic.com>
"""Checked width edits on one board. The native handler repeats preflight on apply."""

import hashlib
import json
import os
import shutil
from contextlib import contextmanager
from decimal import Decimal, ROUND_HALF_UP
from pathlib import Path, PureWindowsPath
from typing import Any, Optional
from uuid import uuid4

_MAX = 2**31 - 1


@contextmanager
def geometry_job(workspace: Path, board: str, keep: bool = True):
    """Serialize writers across processes. The OS releases the lock on exit.

    ``board`` is the name Altium gives the board: a full path, or the bare
    name of one not saved yet. The job's folder is removed on exit unless
    ``keep``; housekeeping trims the kept ones.
    """
    normalized = str(PureWindowsPath(os.path.normpath(board.replace("\\", "/")))).casefold()
    key = hashlib.sha256(normalized.encode("utf-8")).hexdigest()
    root = workspace / "geometry_jobs"
    root.mkdir(exist_ok=True, parents=True)
    with (root / (key + ".lock")).open("a+b") as lock:
        if not lock.tell():
            lock.write(b"0")
            lock.flush()
        lock.seek(0)
        try:
            if os.name == "nt":
                import msvcrt
                msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(lock.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError as exc:
            raise BlockingIOError("Another geometry job holds this board or its lock is unavailable") from exc
        folder = root / uuid4().hex
        folder.mkdir()
        try:
            yield folder
        finally:
            if not keep:
                shutil.rmtree(folder, ignore_errors=True)


def _rows(changes: list[dict]) -> list[tuple]:
    if not changes:
        raise ValueError("Supply at least one width edit")
    seen = set()
    rows = []
    for i, change in enumerate(changes, 1):
        geom = change.get("v")
        layer, net = change.get("layer"), change.get("net")
        target = change.get("new_width")
        if (change.get("target", True) is not True
                or not isinstance(geom, list) or len(geom) != 5
                or any(type(x) is not int or not -_MAX - 1 <= x <= _MAX for x in geom)
                or change.get("k", "track") != "track" or change.get("comp")
                or change.get("keepout") or change.get("in_polygon") or change.get("locked")):
            raise ValueError(f"Row {i} needs a target free track v with five raw integers")
        if any(not isinstance(s, str) or not s or s.strip() != s or any(ord(c) < 32 for c in s)
               for s in (layer, net)):
            raise ValueError(f"Row {i} needs exact layer and net names")
        if type(target) not in (int, float) or not 0 < target <= _MAX / 10000:
            raise ValueError(f"Row {i} needs a positive new_width within Altium's range")
        width = int((Decimal(str(target)) * 10000).to_integral_value(rounding=ROUND_HALF_UP))
        a, b = tuple(geom[:2]), tuple(geom[2:4])
        key = (layer.casefold(), min(a, b), max(a, b))
        if a == b or width == geom[4] or min(width, geom[4]) <= 0 or key in seen:
            raise ValueError(f"Row {i} has duplicate, degenerate or unchanged geometry")
        seen.add(key)
        rows.append((*geom, width, layer, net))
    return rows


def _write(path: Path, rows: list[tuple]) -> bytes:
    data = ("\r\n".join("\t".join(map(str, row)) for row in rows) + "\r\n").encode("utf-8-sig")
    with path.open("xb") as f:
        f.write(data)
    return data


def _confirmed(reply: Any, file: PureWindowsPath, n: int, mode: str) -> bool:
    done = n if mode == "apply" else 0
    return (isinstance(reply, dict) and reply.get("ok") is True and not reply.get("writes_failed")
            and reply.get("mode") == mode and PureWindowsPath(str(reply.get("file"))) == file
            and all(type(reply.get(k)) is int and reply[k] == v
                    for k, v in (("requested", n), ("matched", n), ("attempted", done),
                                 ("applied", done), ("verified", done))))


async def batch_widths(bridge: Any, expect_file: str, changes: list[dict], *,
                       apply: bool = False, repour_names: Optional[list[str]] = None) -> dict:
    file = PureWindowsPath(expect_file)
    if not file.is_absolute() or file.suffix.lower() != ".pcbdoc" or ".." in file.parts:
        raise ValueError("Supply the absolute path of the focused PCB")
    rows = _rows(changes)
    if repour_names is not None and (not repour_names or any(
            not n.strip() or n.strip() != n or "|" in n for n in repour_names)
            or len({n.casefold() for n in repour_names}) != len(repour_names)):
        raise ValueError("Supply distinct nonblank polygon names without pipes, or omit repour_names")
    n = len(rows)
    with geometry_job(Path(bridge.config.workspace_dir), str(file)) as folder:
        plan = folder / "widths.tsv"
        payload = _write(plan, rows)
        result = dict(ok=False, file=str(file), requested=n, apply=apply, plan=str(plan),
                      write_started=False, repour_names=repour_names or [],
                      repour_pending=False, stage="preflight")

        async def send(path: Path, mode: str) -> dict:
            command = "pcb.get_track_width_preview" if mode == "preview" else "pcb.strict_track_widths"
            return await bridge.send_command_async(
                command, {"expect_file": str(file), "in_path": str(path),
                          "count": str(n), "mode": mode}, timeout=300)

        try:
            pre = result["preflight"] = await send(plan, "preview")
            if not _confirmed(pre, file, n, "preview"):
                result["reason"] = "Preflight refused or incomplete. No widths written"
                return result
            if not apply:
                result.update(ok=True, stage="preview")
                return result

            result["stage"] = "backup"
            backup = folder / "before.PcbDoc"
            saved = await bridge.send_command_async(
                "pcb.save_copy_as", {"board_path": str(file), "target_path": str(backup)}, timeout=180)
            if (not isinstance(saved, dict) or saved.get("written") is not True or saved.get("writes_failed")
                    or any(PureWindowsPath(str(saved.get(k))) != file for k in ("source", "open_board_path"))
                    or PureWindowsPath(str(saved.get("target"))) != PureWindowsPath(backup)
                    or not backup.is_file() or backup.stat().st_size == 0):
                result["reason"] = "The open board backup could not be verified. No widths written"
                return result
            result["backup"] = str(backup)
            if plan.read_bytes() != payload:
                result["reason"] = "The plan changed during backup. No widths written"
                return result

            result.update(stage="write", write_started=True, repour_pending=True)
            edit = result["edit"] = await send(plan, "apply")
            if not _confirmed(edit, file, n, "apply"):
                result["reason"] = "Write refused or unconfirmed. Inspect the counters and board before retrying"
                return result

            if repour_names:
                result["stage"] = "repour"
                rep = await bridge.send_command_async(
                    "pcb.repour_polygons", {"names": "|".join(repour_names),
                                             "board_path": str(file)}, timeout=300)
                found = {str(x.get("name", "")).casefold() for x in rep.get("items", [])}
                result["repour"] = rep
                result["repour_pending"] = not (
                    rep.get("repoured") is True and not rep.get("failed") and not rep.get("writes_failed")
                    and rep.get("rebuilt") == len(repour_names)
                    and found == {x.casefold() for x in repour_names})

            result["stage"] = "readback"
            verify = folder / "readback.tsv"
            _write(verify, [(*row[:4], row[5], row[4], *row[6:]) for row in rows])
            check = result["readback"] = await send(verify, "preview")
            if not _confirmed(check, file, n, "preview"):
                result["reason"] = "Fresh readback did not confirm every new width. Inspect before retrying"
                return result
            if repour_names and result["repour_pending"]:
                result["reason"] = "Widths verified but not every requested polygon was rebuilt"
                return result
            result.update(ok=True, stage="verified", verified=n)
            return result
        except Exception as exc:
            result["reason"] = str(exc)
            if result["write_started"]:
                result["inspect_before_retry"] = True
            return result
        finally:
            # Even a timeout retains the plan, any backup and the last known stage.
            try:
                (folder / "result.json").write_text(json.dumps(result, indent=2, ensure_ascii=False),
                                                    encoding="utf-8")
            except OSError as exc:
                result["log_error"] = str(exc)
