# SPDX-License-Identifier: Apache-2.0
# Copyright (c) 2026 George Saliba <george.saliba@salitronic.com>
"""Extension handlers that reported success for nothing, run for real.

Each test extracts the handler and its helpers from main.js verbatim and
runs them under Node against a fake ``eda``, so a fix present in the text
but not in effect fails here.

* sch.create_net_label: the editor returned nothing for twenty labels and
  the reply said only "created: null".
* sch.set_component_properties / sch.modify_components on a net flag: the
  editor refuses to modify a flag at all.
* pcb.import_changes: answered true twice while no component reached the
  board.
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


def _grab(src: str, pattern: str) -> str:
    found = re.search(pattern, src, re.S)
    assert found, f"{pattern!r} is gone from main.js"
    return found.group(0)


def _run(pieces: list[str], fake_eda: str, body: str) -> dict:
    node = shutil.which("node")
    if not node:
        pytest.skip("node is not available to execute the extension code")
    harness = "\n".join(["const handlers = {};", fake_eda, *pieces, body])
    with tempfile.TemporaryDirectory() as tmp:
        script = pathlib.Path(tmp) / "check.mjs"
        script.write_text(harness, encoding="utf-8")
        out = subprocess.run([node, str(script)], capture_output=True,
                             text=True, timeout=30)
    assert out.returncode == 0, out.stderr
    return json.loads(out.stdout.strip().splitlines()[-1])


_SRC = _JS.read_text(encoding="utf-8")
_REQUIRE = _grab(_SRC, r"function requireNumbers\(params, names\) \{.*?\n\}")
_TOUCHES = _grab(_SRC, r"function wireTouchesPoint\(wire, x, y\) \{.*?\n\}")
_LABEL = _grab(_SRC, r"handlers\['sch\.create_net_label'\] = async "
                     r"\(params\) => \{.*?\n\};")
_NET_FLAGS = _grab(_SRC, r"const NET_FLAGS = \[[^\]]*\];")
_GEOMETRY = _grab(_SRC, r"const NET_FLAG_GEOMETRY = \[[^\]]*\];")
_BY_ID = _grab(_SRC, r"async function netFlagsById\(\) \{.*?\n\}")
_NAMED = _grab(_SRC, r"async function netFlagNamed\(primitiveId\) \{.*?\n\}")
_KIND = _grab(_SRC, r"function netFlagKind\(flag\) \{.*?\n\}")
_MOVE = _grab(_SRC, r"async function moveNetFlag\(flag, property\) \{.*?\n\}")
_SET = _grab(_SRC, r"handlers\['sch\.set_component_properties'\] = async "
                   r"\(params\) => \{.*?\n\};")
_EACH = _grab(_SRC, r"async function modifyEach\(modify, changes\) \{.*?\n\}")
_BULK = _grab(_SRC, r"handlers\['sch\.modify_components'\] = async "
                    r"\(params\) => \{.*?\n\};")
_IMPORT = _grab(_SRC, r"handlers\['pcb\.import_changes'\] = async "
                      r"\(params\) => \{.*?\n\};")


# ---- net labels ----------------------------------------------------------

def _label(wires, created="null") -> dict:
    fake = ("const eda = { sch_PrimitiveAttribute: { createNetLabel: "
            f"async () => {created} }}, sch_PrimitiveWire: {{ getAll: "
            f"async () => {json.dumps(wires)} }} }};")
    return _run([_REQUIRE, _TOUCHES, _LABEL], fake,
                "console.log(JSON.stringify(await handlers"
                "['sch.create_net_label']({name: 'VIN', x: 170, y: 305})));")


def test_a_label_with_no_wire_under_it_says_so():
    got = _label([{"line": [0, 0, 10, 0]}])
    assert got["ok"] is False and got["on_wire"] is False
    assert "no wire touches" in got["reason"]


def test_a_label_declined_on_a_wire_says_that_and_offers_the_route():
    got = _label([{"line": [[160, 305, 180, 305]]}])
    assert got["on_wire"] is True and got["ok"] is False
    assert "a wire is there" in got["reason"]
    assert "easyeda_add_wire" in got["reason"]


def test_a_created_label_is_returned_untouched():
    got = _label([], created="({primitiveId: 'L1'})")
    assert got == {"name": "VIN", "created": {"primitiveId": "L1"}}


@pytest.mark.parametrize("line,point,expected", [
    ([0, 0, 10, 0], (5, 0), True),            # on a flat segment
    ([[0, 0, 10, 0], [10, 0, 10, 10]], (10, 6), True),  # second segment
    ([0, 0, 10, 0], (5, 3), False),           # beside it
    ([0, 0, 10, 0], (12, 0), False),          # past the end
    ([0, 0, 10, 10], (5, 5), True),           # diagonal
    ([[0, 0, 10, 0, 10, 10]], (10, 5), True),  # a run with a bend
    # Between two separate runs there is no wire: the end of one run and
    # the start of the next are not joined.
    ([[0, 0, 10, 0], [20, 10, 30, 10]], (15, 5), False),
])
def test_wire_touches_point(line, point, expected):
    got = _run([_TOUCHES], "", "console.log(JSON.stringify(wireTouchesPoint("
               + json.dumps({"line": line}) + f", {point[0]}, {point[1]})));")
    assert got is expected


# ---- moving a net flag ---------------------------------------------------

_FLAG = {"primitiveId": "f1", "componentType": "netflag", "x": 615, "y": 520,
         "rotation": 90, "mirror": False, "net": "GND",
         "component": {"name": "Ground-GND"}}
_PART = {"primitiveId": "c1", "componentType": "part", "x": 0, "y": 0}


def _fake_sheet(create_ok=True) -> str:
    return (
        "const log = [];\n"
        f"const sheet = {json.dumps([_FLAG, _PART])};\n"
        "let made = 0;\n"
        "const eda = { sch_PrimitiveComponent: {\n"
        "  getAll: async () => sheet,\n"
        "  delete: async (ids) => { log.push(['delete', ids]); return true; },\n"
        "  createNetFlag: async (...a) => { log.push(['create', a]); made++;\n"
        f"    return ({'true' if create_ok else 'made > 1'}) ? "
        "{primitiveId: 'new' + made} : undefined; },\n"
        "  modify: async (id, p) => { log.push(['modify', id, p]); "
        "return {primitiveId: id}; },\n"
        "} };"
    )


_FLAG_CODE = [_NET_FLAGS, _GEOMETRY, _BY_ID, _NAMED, _KIND, _MOVE, _SET,
              _EACH, _BULK]


def test_rotating_a_flag_replaces_it_keeping_kind_and_net():
    got = _run(_FLAG_CODE, _fake_sheet(), (
        "const r = await handlers['sch.set_component_properties']("
        "{primitive_id: 'f1', changes: {rotation: 270}});"
        "console.log(JSON.stringify({r, log}));"))
    assert got["r"]["replaced"] == "f1"
    assert got["r"]["modified"] == {"primitiveId": "new1"}
    assert got["log"] == [["delete", ["f1"]],
                          ["create", ["Ground", "GND", 615, 520, 270, False]]]


def test_a_failed_replacement_puts_the_original_back():
    got = _run(_FLAG_CODE, _fake_sheet(create_ok=False), (
        "const r = await handlers['sch.set_component_properties']("
        "{primitive_id: 'f1', changes: {x: 999}});"
        "console.log(JSON.stringify({r, log}));"))
    assert got["r"]["ok"] is False and got["r"]["restored"]
    assert got["log"][-1] == ["create", ["Ground", "GND", 615, 520, 90, False]]


def test_a_non_geometric_change_to_a_flag_is_refused_untouched():
    got = _run(_FLAG_CODE, _fake_sheet(), (
        "let e = null; try { await handlers['sch.set_component_properties']("
        "{primitive_id: 'f1', changes: {designator: 'X'}}); }"
        "catch (err) { e = String(err); }"
        "console.log(JSON.stringify({e, log}));"))
    assert "net flag" in got["e"] and got["log"] == []


def test_a_part_is_still_modified_in_place():
    got = _run(_FLAG_CODE, _fake_sheet(), (
        "await handlers['sch.set_component_properties']("
        "{primitive_id: 'c1', changes: {x: 5}});"
        "console.log(JSON.stringify(log));"))
    assert got == [["modify", "c1", {"x": 5}]]


def test_the_bulk_edit_handles_flags_and_parts_together():
    got = _run(_FLAG_CODE, _fake_sheet(), (
        "const r = await handlers['sch.modify_components']({changes: ["
        "{primitive_id: 'f1', changes: {y: 500}},"
        "{primitive_id: 'c1', changes: {x: 5}}]});"
        "console.log(JSON.stringify({r, log}));"))
    assert got["r"]["applied"] == 2
    assert [entry[0] for entry in got["log"]] == ["delete", "create", "modify"]


# ---- import changes ------------------------------------------------------

def _import(before, after, answer="true") -> dict:
    fake = (
        f"let calls = 0; const states = [{json.dumps(before)}, "
        f"{json.dumps(after)}];\n"
        "const eda = {\n"
        "  pcb_PrimitiveComponent: { getAll: async () => "
        "states[Math.min(calls++, 1)].map((d) => ({designator: d})) },\n"
        f"  pcb_Document: {{ importChanges: async () => {answer} }},\n"
        "};"
    )
    return _run([_IMPORT], fake, (
        "console.log(JSON.stringify(await handlers['pcb.import_changes']"
        "({confirm: true})));"))


def test_an_import_that_left_the_board_empty_fails():
    got = _import([], [])
    assert got["imported"] is True, "the editor's answer is still reported"
    assert got["ok"] is False and "confirmation" in got["reason"]


def test_an_import_reports_what_arrived():
    got = _import([], ["C1", "U1"])
    assert got["added"] == ["C1", "U1"] and got["changed"] is True
    assert "ok" not in got


def test_an_import_with_nothing_new_is_not_a_failure():
    got = _import(["U1"], ["U1"])
    assert got["changed"] is False and "ok" not in got
    assert "already matched" in got["note"]
