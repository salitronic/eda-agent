# SPDX-License-Identifier: Apache-2.0
# Copyright (c) 2026 George Saliba <george.saliba@salitronic.com>
"""proj_remove_document removes a project entry whose file is missing,
and Altium does every read and write of the project file.

A project listed todo.txt and revisions.Txt, both deleted. The removal
refused them ("That document is not in this project"): Altium's logical
documents never hold a missing file. Yet every save wrote the two
entries back. Measured on AD 23.3.1, script 2026.12.02.1: with an empty
file at the path the open project still does not hold the document, a
hidden load of the project file lists it, and after a close and an open
it is an ordinary document that project.remove_document removes.

The Altium below behaves as measured: it lists an entry only while its
file exists, and takes up its members when the project is opened.
"""
from __future__ import annotations

import asyncio
import os
from pathlib import Path

import pytest

from eda_agent import prjpcb_missing
from eda_agent.bridge.exceptions import AltiumError


class _Altium:
    def __init__(self, folder: Path, *listed: str, unsaved=(), keeps=False,
                 opens=True, loads=True, reads=True):
        self.folder = folder
        self.prj = folder / "P.PrjPcb"
        self.prj.write_bytes(b"[Design]\r\n")
        self.listed = list(listed)          # the entries of the saved file
        self.unsaved, self.keeps = list(unsaved), keeps
        self.opens, self.loads, self.reads = opens, loads, reads
        self.sent: list[str] = []
        self.is_open = True
        self._take_up()

    def _with_file(self) -> list[str]:
        return [str(self.folder / n) for n in self.listed
                if (self.folder / n).exists()]

    def _take_up(self):
        self.members = self._with_file()

    def _is_member(self, path: str) -> bool:
        return os.path.normcase(path) in {os.path.normcase(m) for m in self.members}

    async def send_command_async(self, command, params=None, **kw):
        self.sent.append(command)
        params = params or {}
        if command == "project.remove_document":
            path = params["document_path"]
            if not self.is_open or not self._is_member(path):
                raise AltiumError("That document is not in this project",
                                  code="NOT_A_MEMBER")
            self.members = [m for m in self.members
                            if os.path.normcase(m) != os.path.normcase(path)]
            if not self.keeps:
                self.listed = [n for n in self.listed
                               if n.lower() != Path(path).name.lower()]
            return {"removed": True, "project_saved": True,
                    "document_path": path, "project_path": str(self.prj),
                    "members": list(self.members),
                    "file_documents": self._with_file()}
        if command == "project.rewrite_file":
            return {"rewritten": True, "file_documents": self._with_file()}
        if command == "project.file_documents":
            if not self.reads:
                raise AltiumError("project.file_documents is refused: the "
                                  "project is being edited by another Claude "
                                  "session", code="DOCUMENT_IN_USE")
            return {"file_documents": self._with_file() if self.loads else None}
        if command == "project.get_documents":
            return {"documents": [{"file_path": m} for m in self.members]}
        if command == "application.get_open_documents":
            return [{"file_path": p, "unsaved": True} for p in self.unsaved]
        if command == "project.save":
            return {"success": True}
        if command == "project.close":
            assert self.sent[-2] == "project.save", "the project is saved before it closes"
            self.is_open = False
            return {"closed": True}
        if command == "project.open":
            if not self.opens:
                raise AltiumError("could not open", code="OPEN_FAILED")
            self.is_open = True
            self._take_up()
            return {"success": True}
        raise AssertionError(command)


def _tool(monkeypatch, bridge):
    from eda_agent.tools import project
    tools = {}

    class _Mcp:
        def tool(self, *a, **k):
            def deco(fn):
                tools[fn.__name__] = fn
                return fn
            return deco

        def __getattr__(self, name):
            return lambda *a, **k: (lambda fn: fn)

    monkeypatch.setattr(project, "get_bridge", lambda: bridge)
    monkeypatch.setattr("eda_agent.bridge.get_bridge", lambda: bridge)
    project.register_project_tools(_Mcp())
    return tools["proj_remove_document"]


@pytest.fixture
def folder(tmp_path):
    (tmp_path / "a.txt").write_text("x")
    return tmp_path


def _remove(monkeypatch, altium, name, **more):
    return asyncio.run(_tool(monkeypatch, altium)(
        document_path=str(altium.folder / name),
        project_path=str(altium.prj), **more))


def test_a_missing_entry_is_removed_and_the_file_never_opened(folder, monkeypatch):
    altium = _Altium(folder, "a.txt", "todo.txt", "revisions.Txt")
    before = altium.prj.read_bytes()
    out = _remove(monkeypatch, altium, "todo.txt")
    assert out["success"] and out["removed"], out
    assert out["missing_file"] and out["project_reopened"]
    assert out["in_project_file"] is False
    assert altium.listed == ["a.txt", "revisions.Txt"]
    assert altium.prj.read_bytes() == before        # Altium's file, untouched here
    assert not (folder / "todo.txt").exists()       # the placeholder is gone


def test_the_order_is_ask_close_open_remove(folder, monkeypatch):
    altium = _Altium(folder, "a.txt", "todo.txt")
    _remove(monkeypatch, altium, "todo.txt")
    sent = altium.sent
    assert sent[0] == "project.remove_document"      # refused first, as ever
    rest = [c for c in sent[1:] if c in (
        "project.file_documents", "project.save", "project.close", "project.open",
        "project.remove_document", "project.rewrite_file")]
    assert rest == ["project.file_documents", "project.save", "project.close", "project.open",
                    "project.remove_document", "project.rewrite_file"]


def test_the_placeholder_is_there_while_altium_reads_the_file_back(folder, monkeypatch):
    """Altium lists an entry only while its file exists, so the read after
    the removal is honest only with the placeholder still in place."""
    altium = _Altium(folder, "a.txt", "todo.txt", keeps=True)
    out = _remove(monkeypatch, altium, "todo.txt")
    assert out["success"] is False and out["in_project_file"] is True, out
    assert not (folder / "todo.txt").exists()


def test_a_document_never_in_the_project_fails_as_before(folder, monkeypatch):
    altium = _Altium(folder, "a.txt", "todo.txt")
    with pytest.raises(AltiumError):
        _remove(monkeypatch, altium, "never.txt")
    assert "project.close" not in altium.sent
    assert not (folder / "never.txt").exists()


def test_a_document_whose_file_exists_fails_as_before(folder, monkeypatch):
    (folder / "loose.txt").write_text("keep me")
    altium = _Altium(folder, "a.txt")
    with pytest.raises(AltiumError):
        _remove(monkeypatch, altium, "loose.txt")
    assert altium.sent == ["project.remove_document"]
    assert (folder / "loose.txt").read_text() == "keep me"


def test_no_project_path_fails_as_before(folder, monkeypatch):
    altium = _Altium(folder, "a.txt", "todo.txt")
    with pytest.raises(AltiumError):
        asyncio.run(_tool(monkeypatch, altium)(
            document_path=str(folder / "todo.txt")))
    assert altium.sent == ["project.remove_document"]


def test_a_folder_that_is_not_there_is_not_made(folder, monkeypatch):
    altium = _Altium(folder, "a.txt")
    with pytest.raises(AltiumError):
        _remove(monkeypatch, altium, "gone/todo.txt")
    assert not (folder / "gone").exists()


def test_an_unsaved_document_keeps_the_project_open(folder, monkeypatch):
    altium = _Altium(folder, "a.txt", "todo.txt", unsaved=[str(folder / "a.txt")])
    out = _remove(monkeypatch, altium, "todo.txt")
    assert out["success"] is False and out["unsaved"] == [str(folder / "a.txt")]
    assert "a.txt" in out["reason"]
    assert "project.close" not in altium.sent
    assert not (folder / "todo.txt").exists()


def test_saving_switched_off_refuses(folder, monkeypatch):
    from eda_agent import saving
    monkeypatch.setattr(saving, "saving_off", lambda workspace=None: True)
    altium = _Altium(folder, "a.txt", "todo.txt")
    out = _remove(monkeypatch, altium, "todo.txt")
    assert out["success"] is False and "Saving is switched off" in out["reason"]
    assert "project.close" not in altium.sent
    assert not (folder / "todo.txt").exists()


def test_save_project_false_is_refused(folder, monkeypatch):
    altium = _Altium(folder, "a.txt", "todo.txt")
    out = _remove(monkeypatch, altium, "todo.txt", save_project=False)
    assert out["success"] is False and "save_project=False" in out["reason"]
    assert "project.close" not in altium.sent
    assert not (folder / "todo.txt").exists()


def test_a_project_file_altium_cannot_load_changes_nothing(folder, monkeypatch):
    altium = _Altium(folder, "a.txt", "todo.txt", loads=False)
    out = _remove(monkeypatch, altium, "todo.txt")
    assert out["success"] is False and "could not load" in out["reason"]
    assert "project.close" not in altium.sent
    assert not (folder / "todo.txt").exists()


def test_a_project_another_session_holds_is_said_as_altium_said_it(folder, monkeypatch):
    """Seen on AD 23.3.1: the read was refused (DOCUMENT_IN_USE) and the
    reply said the file could not be loaded."""
    altium = _Altium(folder, "a.txt", "todo.txt", reads=False)
    out = _remove(monkeypatch, altium, "todo.txt")
    assert out["success"] is False and "another Claude session" in out["reason"]
    assert "could not load" not in out["reason"]
    assert "project.close" not in altium.sent
    assert not (folder / "todo.txt").exists()


def test_a_project_that_does_not_open_again_is_said(folder, monkeypatch):
    altium = _Altium(folder, "a.txt", "todo.txt", opens=False)
    out = _remove(monkeypatch, altium, "todo.txt")
    assert out["success"] is False and out["project_closed"] is True
    assert "proj_open" in out["reason"]
    assert not (folder / "todo.txt").exists()


def test_a_placeholder_that_gained_content_is_left_alone(tmp_path):
    kept = tmp_path / "kept.txt"
    kept.write_text("someone wrote here")
    prjpcb_missing.drop_placeholder(str(kept))
    assert kept.read_text() == "someone wrote here"
    empty = tmp_path / "empty.txt"
    empty.write_bytes(b"")
    prjpcb_missing.drop_placeholder(str(empty))
    assert not empty.exists()
    prjpcb_missing.drop_placeholder(None)
    prjpcb_missing.drop_placeholder(str(tmp_path / "never.txt"))


def test_a_list_removes_missing_and_real_and_refuses_the_unknown(folder, monkeypatch):
    (folder / "keep.txt").write_text("x")
    altium = _Altium(folder, "a.txt", "todo.txt", "keep.txt", "revisions.Txt")
    from eda_agent.prjpcb import removals_together
    from eda_agent.tools.project import _removal_params
    monkeypatch.setattr("eda_agent.bridge.get_bridge", lambda: altium)
    handler = removals_together("project.remove_document", _removal_params)
    out = asyncio.run(handler([
        {"document_path": str(folder / "todo.txt")},
        {"document_path": str(folder / "keep.txt")},
        {"document_path": str(folder / "never.txt")},
        {"document_path": str(folder / "revisions.Txt")}],
        {"project_path": str(altium.prj)}))
    assert out["succeeded"] == 3 and out["failed"] == 1, out
    assert [bool(i.get("missing_file")) for i in out["items"]] == [
        True, False, False, True]
    assert altium.listed == ["a.txt"]
    assert sorted(p.name for p in folder.iterdir()) == [
        "P.PrjPcb", "a.txt", "keep.txt"]


def test_nothing_in_the_module_opens_a_project_file():
    """The placeholder is the only file this module creates, and it is a
    document's path, never the project's."""
    src = Path(prjpcb_missing.__file__).read_text(encoding="utf-8")
    assert src.count("open(") == 1 and 'open(document_path, "xb")' in src
    for word in (".write(", "write_text", "write_bytes", "read_text",
                 "read_bytes", "subprocess"):
        assert word not in src
