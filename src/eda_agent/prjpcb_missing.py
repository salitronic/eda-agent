# SPDX-License-Identifier: Apache-2.0
# Copyright (c) 2026 George Saliba <george.saliba@salitronic.com>
"""Remove a project entry whose file is missing, through Altium.

A project file can list a document whose file was deleted. Altium holds
no document for such an entry that a call can remove, and writes the
entry back on every save. Measured on AD 23.3.1 with a project listing
a.txt (there), b.txt and c.txt (deleted): the open project's logical
documents hold a.txt alone, and so does a hidden load of the file;
DM_RemoveSourceDocument with b.txt's full path or bare name raises
nothing and removes nothing; a document added afterwards is written as
[Document4]; putting a file back at the path and adding it makes a
second entry beside the first.

What Altium does do is load an entry whose file it finds. Measured on
AD 23.3.1, script 2026.12.02.1: with an empty file put at the missing
path the open project still does not hold it, but a hidden load of the
project file lists it, and after the project is closed and opened again
it is an ordinary document (an empty .txt and an empty .SchDoc both
were). project.remove_document then removes it and the rewrite leaves
the file without it.

So the route is: an empty placeholder at the path, Altium asked whether
the saved file lists it, the project closed and opened, the ordinary
removal, the placeholder deleted. Altium does every read and write of
the project file; nothing here opens it. The placeholder is created only
where no file is and deleted only while it is still empty.

Altium's hidden load of the saved file closes the document windows of
the open project (seen on AD 23.3.1, script 2026.12.02.1: a sheet in
front was closed by it, and one with unsaved edits lost them). So the
unsaved check comes before that question, not after it.
"""
from __future__ import annotations

import os
from typing import Any, Optional


def _same(a: str, b: str) -> bool:
    return os.path.normcase(os.path.normpath(a)) == os.path.normcase(
        os.path.normpath(b))


def may_be_missing_entry(project_path: Optional[str], document_path: str) -> bool:
    """Whether a refused removal is worth asking Altium about: a project
    is named, the document has no file, and its folder is there."""
    return bool(
        project_path and document_path
        and os.path.isfile(project_path)
        and not os.path.lexists(document_path)
        and os.path.isdir(os.path.dirname(os.path.abspath(document_path))))


def drop_placeholder(path: Optional[str]) -> None:
    """Delete a placeholder this module made, while it is still empty."""
    if not path:
        return
    try:
        if os.path.isfile(path) and os.path.getsize(path) == 0:
            os.remove(path)
    except OSError:
        pass


async def _unsaved_members(bridge, project_path: str) -> Optional[list[str]]:
    """Open documents of the project that hold unsaved changes; None when
    that cannot be established."""
    try:
        docs = await bridge.send_command_async(
            "project.get_documents", {"project_path": project_path})
        opened = await bridge.send_command_async(
            "application.get_open_documents", {})
    except Exception:                                     # noqa: BLE001
        return None
    if isinstance(docs, dict):
        docs = docs.get("documents")
    if isinstance(opened, dict):
        opened = opened.get("documents")
    if not isinstance(docs, list) or not isinstance(opened, list):
        return None
    members = {os.path.normcase(str(d.get("file_path", "")))
               for d in docs if isinstance(d, dict)}
    members.add(os.path.normcase(project_path))
    return [str(d.get("file_path")) for d in opened if isinstance(d, dict)
            and os.path.normcase(str(d.get("file_path", ""))) in members
            and (d.get("unsaved") or d.get("edited") or d.get("modified"))]


async def _file_lists(bridge, project_path: str, document_path: str) -> Optional[bool]:
    """Whether the saved project file, as Altium loads it, lists the
    document. None when Altium could not load it. A refusal of the read
    (the project is another session's) is raised as it came."""
    reply = await bridge.send_command_async(
        "project.file_documents", {"project_path": project_path}) or {}
    listed = reply.get("file_documents") if isinstance(reply, dict) else None
    if not isinstance(listed, list):
        return None
    return any(_same(str(p), document_path) for p in listed)


def _refusal(project_path: str, document_path: str, reason: str,
             **more: Any) -> dict[str, Any]:
    return {"success": False, "removed": False, "missing_file": True,
            "document_path": document_path, "project_path": project_path,
            "reason": reason, **more}


async def reopen_with_placeholder(bridge, project_path: str,
                                  document_path: str) -> dict[str, Any]:
    """Make a missing entry an ordinary document of the open project.

    Returns ``{"ready": True, "placeholder": path}`` when the project was
    closed and opened with an empty file at the path and now holds the
    document: remove it with project.remove_document, then call
    ``drop_placeholder``. Otherwise ``{"ready": False, "refusal": ...}``,
    where the refusal is the reply to give, or None when the project file
    does not list the document at all (the first refusal stands).
    """
    def no(reason: str, **more: Any) -> dict[str, Any]:
        return {"ready": False,
                "refusal": _refusal(project_path, document_path, reason, **more)}

    why = ("no file is at this path. If the project file lists it, Altium "
           "holds no document for it that a call can remove, and it comes "
           "out only after the project is closed and opened with a file "
           "there. ")
    from .saving import saving_off
    if saving_off():
        return no(why + "Saving is switched off on the bridge dashboard, "
                        "and the removal saves the project")
    unsaved = await _unsaved_members(bridge, project_path)
    if unsaved is None:
        return no(why + "Whether the project's documents hold unsaved changes "
                        "could not be read, so it was not closed")
    if unsaved:
        return no(why + "These documents of the project hold unsaved changes; "
                        "save or discard them, then call again: "
                        + ", ".join(unsaved), unsaved=unsaved)
    try:
        with open(document_path, "xb"):
            pass
    except OSError as exc:
        return no(why + f"An empty file could not be put there ({exc})")
    try:
        try:
            listed = await _file_lists(bridge, project_path, document_path)
        except Exception as exc:                          # noqa: BLE001
            drop_placeholder(document_path)
            return no(why + f"Altium refused to read the project file ({exc}); "
                            f"nothing was changed")
        if listed is None:
            drop_placeholder(document_path)
            return no(why + "Altium could not load the project file to say "
                            "whether it lists the document; nothing was changed")
        if not listed:
            drop_placeholder(document_path)
            return {"ready": False, "refusal": None}
        # The project file is saved before the close. Whether it holds
        # unsaved changes cannot be read from a script (an OutJob added
        # and taken out again leaves it so), and closing it then raised
        # Altium's Save changes? prompt. The removal saves it anyway.
        try:
            await bridge.send_command_async(
                "project.save", {"project_path": project_path})
        except Exception as exc:                          # noqa: BLE001
            drop_placeholder(document_path)
            return no(f"the project could not be saved before closing ({exc}); "
                      f"it was not closed")
        try:
            closed = await bridge.send_command_async(
                "project.close", {"project_path": project_path, "save": True}) or {}
        except Exception as exc:                          # noqa: BLE001
            drop_placeholder(document_path)
            return no(f"the project could not be closed ({exc}); nothing was changed")
        if isinstance(closed, dict) and closed.get("closed") is False:
            drop_placeholder(document_path)
            return no("Altium did not close the project; nothing was changed")
        try:
            await bridge.send_command_async(
                "project.open", {"project_path": project_path})
        except Exception as exc:                          # noqa: BLE001
            drop_placeholder(document_path)
            return no(f"the project was closed and did not open again ({exc}); "
                      f"open it with proj_open. The entry is still in its file",
                      project_closed=True)
    except BaseException:
        drop_placeholder(document_path)
        raise
    return {"ready": True, "placeholder": document_path}


def mark(reply: Any) -> Any:
    """Say in a removal's reply that it took this route."""
    if isinstance(reply, dict):
        reply["missing_file"] = True
        reply["project_reopened"] = True
        reply["note"] = (
            "the file of this entry was missing, so Altium held no document "
            "a call could remove: an empty file was put at the path, the "
            "project closed and opened, the document removed and the empty "
            "file deleted. The project's document windows closed with it; "
            "open the ones you need")
    return reply
