# SPDX-License-Identifier: Apache-2.0
# Copyright (c) 2026 George Saliba <george.saliba@salitronic.com>
"""No half-finished write is left beside a source file.

An editor that writes ``name.tmp.<pid>.<hex>`` and then renames it over
``name`` leaves the temporary file behind when the rename fails (Dropbox
holding the target is the usual cause). Git ignores the pattern, so the
leftovers pile up unseen. Packaging excludes them too, and that is checked
here as well.
"""
from __future__ import annotations

import re
import tomllib
from pathlib import Path

_ROOT = Path(__file__).resolve().parents[1]
_TREES = ("src", "scripts", "docs", "tests", "extensions")
_SKIP = {"__pycache__", "node_modules", ".git"}
_LEFTOVER = re.compile(r"\.tmp\.\d+\.[0-9a-f]+$")


def _leftovers() -> list[str]:
    found = []
    for tree in _TREES:
        base = _ROOT / tree
        if not base.is_dir():
            continue
        for path in base.rglob("*.tmp.*"):
            if _SKIP.intersection(path.relative_to(_ROOT).parts):
                continue
            if path.is_file() and _LEFTOVER.search(path.name):
                found.append(path.relative_to(_ROOT).as_posix())
    return sorted(found)


def test_no_temporary_write_is_left_in_the_tree():
    found = _leftovers()
    assert not found, (
        "temporary files from interrupted writes; compare each with the file "
        f"beside it, keep any edit it holds, then delete it: {found}")


def test_the_pattern_matches_what_an_interrupted_write_leaves():
    assert _LEFTOVER.search("PCB.pas.tmp.31596.0db2b54089a5")
    assert _LEFTOVER.search("generic.py.tmp.20132.55875ca0ae17")
    assert not _LEFTOVER.search("PCB.pas")
    assert not _LEFTOVER.search("notes.tmp.md")


def test_packages_never_carry_a_temporary_file():
    cfg = tomllib.loads((_ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    targets = cfg["tool"]["hatch"]["build"]["targets"]
    for target in ("wheel", "sdist"):
        assert "**/*.tmp.*" in targets[target]["exclude"], target
