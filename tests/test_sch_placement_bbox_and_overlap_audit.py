# SPDX-License-Identifier: Apache-2.0
# Copyright (c) 2026 George Saliba <george.saliba@salitronic.com>
"""Tests for schematic placement bounding boxes and VisibleLabels wiring."""

from __future__ import annotations

from pathlib import Path

from eda_agent.design.audit import _parse_visible_labels

REPO_ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = REPO_ROOT / "scripts" / "altium"


def _read_pas(name: str) -> str:
    return (SCRIPTS / name).read_text(encoding="utf-8")


def test_utils_pas_defines_visual_bbox_helpers() -> None:
    src = _read_pas("Utils.pas")
    for sym in (
        "Function SchNormalizeRectMils(",
        "Function SchSanitizeLabelToken(",
        "Procedure SchAppendVisibleLabelBox(",
        "Procedure SchCollectComponentVisuals(",
        "Function SchComponentBBoxFieldsJson(",
        "Function SchComponentVisibleLabelsStr(",
    ):
        assert sym in src, f"{sym} missing from Utils.pas"
    assert '"bbox":{"x1":' in src
    assert ',"body_bbox":{"x1":' in src
    assert ',"visible_labels":[' in src
    # Ensures Comment is deduplicated when Altium also returns it in eParameter iteration.
    assert "SeenComment" in src


def test_dblib_place_one_attaches_bbox_fields() -> None:
    src = _read_pas("Library.pas")
    start = src.index("Function DbLibPlaceOne(")
    end = src.index("Function Lib_PlaceDbLibComponent(", start)
    body = src[start:end]
    assert "BBoxJson := SchComponentBBoxFieldsJson(Comp);" in body
    assert "If BBoxJson <> '' Then" in body


def test_generic_pas_exposes_visible_labels_and_placed_bboxes() -> None:
    src = _read_pas("Generic.pas")
    # 1. obj_query property handler
    prop_start = src.index("Else If PropName = 'VisibleLabels' Then")
    prop_snip = src[prop_start:prop_start + 350]
    assert "Obj.ObjectId <> eSchComponent" in prop_snip
    assert "SchComponentVisibleLabelsStr(Comp)" in prop_snip

    # 2. sch_place_components batch handler
    place_start = src.index("Function Gen_PlaceSchComponentsFromLibrary(")
    place_end = src.index("Function Gen_PlaceSchVaultComponents(", place_start)
    place_body = src[place_start:place_end]
    assert "BBoxJson := SchComponentBBoxFieldsJson(Comp);" in place_body
    assert ',"placed_bboxes":[' in place_body


def test_parse_visible_labels_handles_colons_inverted_coords_and_junk() -> None:
    raw = (
        "Designator:Q6@10840,3750,10700,3660|"
        "Comment:Ratio 1:2 10k@10700,3100,11592,3200|"
        "Degenerate:Zero@100,100,100,100|"
        "MalformedNoAt|"
        "BadCoords:X@1,2,foo,4"
    )
    boxes = _parse_visible_labels({"VisibleLabels": raw}, "Q6", "sheet.SchDoc")
    assert len(boxes) == 2

    desig, comm = boxes
    assert desig.label == "Q6.Designator(Q6)"
    assert desig.owner == "Q6"
    assert (desig.x1, desig.y1, desig.x2, desig.y2) == (10700, 3660, 10840, 3750)

    assert comm.label == "Q6.Comment(Ratio 1:2 10k)"
    assert (comm.x1, comm.y1, comm.x2, comm.y2) == (10700, 3100, 11592, 3200)
