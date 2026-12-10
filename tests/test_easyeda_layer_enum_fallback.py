# SPDX-License-Identifier: Apache-2.0
# Copyright (c) 2026 George Saliba <george.saliba@salitronic.com>
"""Layer names must still resolve when EPCB_LayerId is not injected.

Measured on EasyEDA Pro running in Edge: the global ``EPCB_LayerId`` is
absent, while ``pcb_Layer.getAllLayers()`` answers with every layer as
``{id, name}``. Every command that takes a layer resolved it through
the missing global, so no track, outline, pour, text or pad could be
drawn at all, and each failed with the same message.

The fallback rebuilds the enum from the editor's own list, so the
numbers still come from the running editor and nothing here hardcodes
their numbering. These tests execute the extension's real code under
Node against a fake editor, so a fallback that is present in the text
but never consulted fails here.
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

#: The live editor's answer, trimmed to the layers that matter here.
_LAYERS = [
    {"id": 1, "name": "Top Layer"},
    {"id": 2, "name": "Bottom Layer"},
    {"id": 3, "name": "Top Silkscreen Layer"},
    {"id": 11, "name": "Board Outline Layer"},
    {"id": 12, "name": "Multi-Layer"},
    {"id": 13, "name": "Document Layer"},
    {"id": 15, "name": "Inner1"},
]


def _extract(src: str, pattern: str) -> str:
    found = re.search(pattern, src, re.S)
    assert found, f"{pattern!r} is gone from main.js"
    return found.group(0)


def _resolve(names, layers=_LAYERS, injected=None) -> dict:
    """Run the real resolution path and return name -> value or error."""
    node = shutil.which("node")
    if not node:
        pytest.skip("node is not available to execute the extension code")
    src = _JS.read_text(encoding="utf-8")
    pieces = [
        _extract(src, r"let layerEnumFromEditor = null;"),
        _extract(src, r"function layerKeysFor\(displayName\) \{.*?\n\}"),
        _extract(src, r"async function primeLayerEnum\(\) \{.*?\n\}"),
        _extract(src, r"function injectedEnum\(name\) \{.*?\n\}"),
        _extract(src, r"function enumValue\(enumObject, name, what\) \{.*?\n\}"),
    ]
    harness = "\n".join([
        "const eda = { pcb_Layer: { getAllLayers: async () => "
        + json.dumps(layers) + " } };",
        ("globalThis.EPCB_LayerId = " + json.dumps(injected) + ";")
        if injected is not None else "",
        *pieces,
        "const out = {};",
        "await primeLayerEnum();",
        "for (const n of " + json.dumps(names) + ") {",
        "  try { out[n] = enumValue(injectedEnum('EPCB_LayerId'), n, 'layer'); }",
        "  catch (e) { out[n] = 'ERROR: ' + e.message; }",
        "}",
        "console.log(JSON.stringify(out));",
    ])
    with tempfile.TemporaryDirectory() as tmp:
        script = pathlib.Path(tmp) / "check.mjs"
        script.write_text(harness, encoding="utf-8")
        out = subprocess.run([node, str(script)], capture_output=True,
                             text=True, timeout=30)
    assert out.returncode == 0, out.stderr
    return json.loads(out.stdout.strip())


def test_names_resolve_from_the_editor_when_the_enum_is_missing():
    got = _resolve(["TOP", "BOTTOM", "TOP_SILKSCREEN", "BOARD_OUTLINE",
                    "MULTI", "DOCUMENT", "INNER1", "INNER_1"])
    assert got == {
        "TOP": 1, "BOTTOM": 2, "TOP_SILKSCREEN": 3, "BOARD_OUTLINE": 11,
        "MULTI": 12, "DOCUMENT": 13, "INNER1": 15, "INNER_1": 15,
    }


def test_lowercase_names_resolve_as_before():
    """enumValue upper-cases the name; the fallback must not change that."""
    assert _resolve(["top", "board_outline"]) == {"top": 1, "board_outline": 11}


def test_an_unknown_name_is_still_refused_with_the_known_names():
    message = _resolve(["TOPP"])["TOPP"]
    assert message.startswith("ERROR")
    assert "BOARD_OUTLINE" in message


def test_the_injected_enum_wins_when_present():
    """The fallback is a fallback: a runtime that injects the enum is
    read exactly as before, even where the two would disagree."""
    got = _resolve(["TOP"], injected={"TOP": 99})
    assert got == {"TOP": 99}


def test_no_layer_list_keeps_the_original_explicit_error():
    message = _resolve(["TOP"], layers=[])["TOP"]
    assert "EPCB_LayerId is not available" in message


def test_board_commands_prime_the_fallback_before_running():
    src = _JS.read_text(encoding="utf-8")
    dispatch = src.index("const handler = handlers[command];")
    prime = src.index("await primeLayerEnum();", dispatch)
    run = src.index("handler(params || {})", dispatch)
    assert prime < run, (
        "primeLayerEnum must run before the handler, or the first board "
        "command after a reload still fails")
