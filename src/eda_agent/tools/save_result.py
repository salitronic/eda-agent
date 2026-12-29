# SPDX-License-Identifier: Apache-2.0
# Copyright (c) 2026 George Saliba <george.saliba@salitronic.com>
"""What a ``project.save`` reply says was not written.

The handler answers success whatever the saves did; the dispatcher adds the
files that did not reach the disk beside it.
"""
from __future__ import annotations

import ntpath
from typing import Any


def not_saved(reply: Any) -> str:
    """Why the save is not complete, or ``""`` when everything was written."""
    if not isinstance(reply, dict):
        return ""
    held = [str(p) for p in reply.get("read_only_not_saved") or []]
    names = {ntpath.basename(p).lower() for p in held}
    at = [str(w) for w in reply.get("writes_failed_at") or []]
    failed = int(reply.get("writes_failed") or 0)
    rest = [w for w in at if w.split(":", 1)[-1].lower() not in names]
    said = []
    if failed and len(rest) < len(at):
        said.append(f"marked read-only on disk, with edits not written: {', '.join(held)}. "
                    "Check the file out or clear the attribute, then save again")
    if failed and (rest or not at):
        more = f" and {failed - len(at)} more" if at and failed > len(at) else ""
        said.append(f"not written: {', '.join(rest) or 'not named'}{more}. Altium may "
                    "decline a save while a command is active: run "
                    "app_exit_active_command and save again")
    # A read-only project file without edits has nothing to write.
    project = ntpath.basename(str(reply.get("project_path") or "")).lower()
    if (reply.get("project_file_saved") is False and project not in names
            and not any(w.split(":", 1)[-1].lower() == project for w in rest)):
        said.append("the project file itself was not written")
    return "; ".join(said)
