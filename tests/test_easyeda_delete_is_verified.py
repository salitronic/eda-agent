# SPDX-License-Identifier: Apache-2.0
# Copyright (c) 2026 George Saliba <george.saliba@salitronic.com>
"""A delete reports what left the document, not what was asked for.

Measured on a live board: fourteen track ids passed to delete, the
editor answered true, and every track was still there. EasyEDA re-ids a
track when it splits or merges it, and a batch containing a retired id
deleted nothing, while the handler reported {deleted: true, count: 14}.

These run the extension's real deleteAndVerify under Node against a fake
primitive class, so a check present in the text but not in effect fails.
"""

from __future__ import annotations

import json
import pathlib
import re
import shutil
import subprocess
import tempfile

import pytest

_JS = (pathlib.Path(__file__).resolve().parent.parent
       / "extensions" / "easyeda" / "main.js")


def _run(existing, requested, behaviour="normal", read_back=True) -> dict:
    """Delete ``requested`` from a fake document holding ``existing``.

    behaviour: "normal" removes what it is given; "batch_fails_on_stale"
    removes nothing if any id is unknown (the measured editor); "noop"
    answers true and removes nothing.
    """
    node = shutil.which("node")
    if not node:
        pytest.skip("node is not available to execute the extension code")
    src = _JS.read_text(encoding="utf-8")
    found = re.search(
        r"async function deleteAndVerify\(cls, ids, kind\) \{.*?\n\}", src,
        re.S)
    assert found, "deleteAndVerify is gone from main.js"
    harness = "\n".join([
        found.group(0),
        "const ids = new Set(" + json.dumps(existing) + ");",
        "const behaviour = " + json.dumps(behaviour) + ";",
        "const cls = {",
        "  delete: async (batch) => {",
        "    if (behaviour === 'noop') return true;",
        "    if (behaviour === 'batch_fails_on_stale'",
        "        && batch.some((i) => !ids.has(i))) return true;",
        "    for (const i of batch) ids.delete(i);",
        "    return true;",
        "  },",
        ("  getAllPrimitiveId: async () => [...ids]," if read_back else ""),
        "};",
        "const out = await deleteAndVerify(cls, "
        + json.dumps(requested) + ", 'line');",
        "out.left = [...ids].sort();",
        "console.log(JSON.stringify(out));",
    ])
    with tempfile.TemporaryDirectory() as tmp:
        script = pathlib.Path(tmp) / "check.mjs"
        script.write_text(harness, encoding="utf-8")
        out = subprocess.run([node, str(script)], capture_output=True,
                             text=True, timeout=30)
    assert out.returncode == 0, out.stderr
    return json.loads(out.stdout.strip())


def test_a_clean_delete_reports_every_id_gone():
    got = _run(["a", "b", "c"], ["a", "b"])
    assert got["deleted"] is True and got["count"] == 2
    assert got["deleted_ids"] == ["a", "b"] and got["left"] == ["c"]
    assert "ok" not in got


def test_a_stale_id_no_longer_sinks_the_batch():
    """The measured failure: retired ids alongside live ones."""
    got = _run(["a", "b"], ["a", "gone", "b"],
               behaviour="batch_fails_on_stale")
    assert got["left"] == [], "the ids that exist must still be deleted"
    assert got["count"] == 2 and got["not_found"] == ["gone"]
    assert got["ok"] is False and got["deleted"] is False
    assert "read the ids again" in got["reason"]


def test_an_editor_that_says_true_and_deletes_nothing_is_caught():
    got = _run(["a", "b"], ["a", "b"], behaviour="noop")
    assert got["editor_answer"] is True
    assert got["deleted"] is False and got["count"] == 0
    assert got["still_present"] == ["a", "b"] and got["ok"] is False


def test_nothing_on_the_document_sends_nothing():
    got = _run(["a"], ["x", "y"])
    assert got["editor_answer"] is None and got["count"] == 0
    assert got["left"] == ["a"] and got["ok"] is False


def test_without_a_read_back_it_says_it_did_not_verify():
    got = _run(["a"], ["a"], read_back=False)
    assert got["verified"] is False


def test_both_delete_handlers_use_it():
    src = _JS.read_text(encoding="utf-8")
    for handler, table in (("pcb.delete_primitives", "DELETERS"),
                           ("sch.delete_primitives", "SCH_DELETERS")):
        body = re.search(
            r"handlers\['" + re.escape(handler) + r"'\] = async \(params\) "
            r"=> \{.*?\n\};", src, re.S)
        assert body, f"{handler} is gone"
        assert f"deleteAndVerify({table}[kind]()" in body.group(0), (
            f"{handler} must report the read-back outcome, not the "
            f"editor's answer")
