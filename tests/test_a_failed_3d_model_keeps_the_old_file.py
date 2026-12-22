# SPDX-License-Identifier: Apache-2.0
# Copyright (c) 2026 George Saliba <george.saliba@salitronic.com>
"""A STEP build that fails leaves the model already there as it was.

write_step deleted the file at its path before each writer ran. A rebuild
with a wrong number in it failed in every writer, answered ok false, and
the footprint's previous .step was gone, which the reply did not say. The
file is now written beside its target and moved over it once finished.
"""
from __future__ import annotations

from types import SimpleNamespace

import pytest

from eda_agent.design import models3d

OLD = b"ISO-10303-21; the model before"
NEW = b"ISO-10303-21; the model after"
PLAN = SimpleNamespace(from_drawing=True, uncited=[], solids=[])


def _writer(data, seen=None, fail=False):
    def write(plan, path, *rest):
        if seen is not None:
            seen.append(path)
        path.write_bytes(data)
        if fail:
            raise RuntimeError("the mark reaches past the face it is on")
    return write


@pytest.fixture
def target(tmp_path):
    path = tmp_path / "3D" / "part.step"
    path.parent.mkdir()
    path.write_bytes(OLD)
    return path


@pytest.mark.parametrize("data, fail", [(NEW, True), (b"not a model", False)])
def test_the_old_file_is_kept_when_the_build_fails(monkeypatch, target, data, fail):
    monkeypatch.setattr(models3d, "_write_cadquery", _writer(data, fail=fail))
    got = models3d.write_step(PLAN, target, writers=["cadquery"])
    assert got["ok"] is False and len(got["tried"]) == 1
    assert target.read_bytes() == OLD
    assert [p.name for p in target.parent.iterdir()] == ["part.step"]


def test_a_finished_file_replaces_the_old_one(monkeypatch, target):
    seen = []
    monkeypatch.setattr(models3d, "_write_cadquery", _writer(NEW, seen))
    got = models3d.write_step(PLAN, target, writers=["cadquery"])
    assert got["ok"] is True and got["path"] == str(target)
    assert target.read_bytes() == NEW
    # Written elsewhere under the same name: its suffix gives the format.
    assert seen[0] != target and seen[0].name == target.name
    assert [p.name for p in target.parent.iterdir()] == ["part.step"]


def test_the_next_writer_is_tried_after_one_that_failed(monkeypatch, target):
    monkeypatch.setattr(models3d, "_write_cadquery", _writer(NEW, fail=True))
    monkeypatch.setattr(models3d, "_write_freecad", _writer(NEW))
    monkeypatch.setattr(models3d, "_cadquery_only", lambda plan: [])
    got = models3d.write_step(PLAN, target, writers=["cadquery", "freecad"])
    assert got["ok"] is True and got["writer"] == "freecad"
    assert target.read_bytes() == NEW
