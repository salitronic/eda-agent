# SPDX-License-Identifier: Apache-2.0
# Copyright (c) 2026 George Saliba <george.saliba@salitronic.com>
"""Assembler placement drafts from native Altium pick-and-place CSV exports."""

from __future__ import annotations

import argparse
import csv
import json
import math
from pathlib import Path
from typing import Any

from .csv_text import text_cell


def _unique(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError(f"duplicate profile key: {key}")
        result[key] = value
    return result


def _number(value):
    if isinstance(value, bool) or not math.isfinite(float(value)):
        raise ValueError(f"invalid number: {value}")
    return float(value)


def _degrees(value):
    return round(value % 360, 8) % 360


def _xy(angle, dx, dy):
    c, s = math.cos(math.radians(angle)), math.sin(math.radians(angle))
    return c * dx - s * dy, s * dx + c * dy


def _source(path):
    raw = path.read_bytes()
    try:
        text = raw.decode("utf-8-sig")
    except UnicodeDecodeError:
        text = raw.decode("cp1252")
    reader = csv.reader(text.splitlines(keepends=True), strict=True)
    header = ["Designator", "Comment", "Layer", "Footprint", "Center-X(mm)",
              "Center-Y(mm)", "Rotation", "Description"]
    for row in reader:
        if row == header:
            break
    else:
        raise ValueError("expected native Altium Center-X(mm)/Center-Y(mm) export")
    parts = {}
    for row in reader:
        if not row:
            continue
        if len(row) != len(header):
            raise ValueError(f"wrong field count on line {reader.line_num}")
        ref, comment, layer, footprint, x, y, angle, _ = row
        key = ref.strip().casefold()
        if not key or key in parts or not footprint.strip():
            raise ValueError(f"missing or duplicate reference or empty footprint: {ref}")
        if layer not in ("TopLayer", "BottomLayer"):
            raise ValueError(f"{ref}: unexpected layer {layer}")
        parts[key] = (ref, comment, layer[:-5], footprint, _number(x), _number(y),
                      _degrees(_number(angle)))
    if not parts:
        raise ValueError("empty pick-and-place export")
    return parts


def _transform(rule):
    turn = _number(rule["turn_deg"])
    offset = rule["offset_mm"]
    if not isinstance(offset, list) or len(offset) != 2:
        raise ValueError("offset_mm must be an array of two coordinates")
    dx, dy = offset
    return turn, _number(dx), _number(dy)


def prepare_cpl(pick_place_csv: str, profile_json: str, output_dir: str) -> dict[str, Any]:
    """Create a new review directory only after every mapping has resolved."""
    try:
        return _prepare(Path(pick_place_csv), Path(profile_json), Path(output_dir))
    except (OSError, ValueError, KeyError, TypeError, AttributeError, csv.Error,
            OverflowError) as exc:
        return {"ok": False, "reason": str(exc)}


def _prepare(source: Path, profile_path: Path, dest: Path):
    if source.suffix.lower() != ".csv" or profile_path.suffix.lower() != ".json":
        raise ValueError("expected a CSV export and a JSON profile")
    profile = json.loads(profile_path.read_text(encoding="utf-8-sig"),
                         object_pairs_hook=_unique)
    if profile["version"] != 1 or not profile["assembler"].strip():
        raise ValueError("expected a named version 1 profile")
    frame = profile["file_angles"]
    if frame not in ("component-side-ccw", "board-top-ccw"):
        raise ValueError("unrecognised file angle convention")
    rules = {}
    for rule in profile["rules"]:
        key = (rule["footprint"], rule["mpn"])
        if key in rules or not all(v.strip() for v in key):
            raise ValueError(f"duplicate or empty rule: {key}")
        rules[key] = _transform(rule)
    board = profile["boards"][source.name]
    parts = _source(source)
    refs = {row[0] for row in parts.values()}
    if refs != set(board):
        raise ValueError(f"unmapped {sorted(refs - set(board))}, missing {sorted(set(board) - refs)}")
    draft, audit = [], []
    turns = shifts = 0
    for ref, comment, side, fp, x, y, angle in parts.values():
        assignment = board[ref]
        role = assignment["role"]
        if (assignment["comment"], assignment["side"], assignment["footprint"]) != (
                comment, side, fp):
            raise ValueError(f"{ref}: comment, side or footprint changed")
        if role not in ("place", "hand", "omit"):
            raise ValueError(f"{ref}: unknown placement role {role}")
        mpn = assignment.get("mpn", "")
        raw = [ref, role, fp, mpn, side, x, y, angle]
        if role != "place":
            audit.append(raw + [""] * 7)
            continue
        if not mpn.strip():
            raise ValueError(f"{ref}: missing assembly MPN")
        if "override" in assignment:
            turn, dx, dy = _transform(assignment["override"])
            origin = "reference"
        elif (fp, mpn) in rules:
            turn, dx, dy = rules[fp, mpn]
            origin = "model"
        else:
            raise ValueError(f"{ref}: no exact rule for {fp} / {mpn}")
        bottom = side == "Bottom"
        # View the populated face. The offset is measured in the assembler
        # model's zero frame, so it turns with the model, not the board.
        face = _degrees((180 - angle if bottom else angle) + turn)
        sx, sy = _xy(face, dx, dy)
        if bottom:
            sx = -sx
        tx, ty = _number(x + sx), _number(y + sy)
        out_angle = _degrees(180 - face if bottom and frame == "board-top-ccw" else face)
        turns += out_angle != angle
        shifts += bool(dx or dy)
        draft.append([ref, f"{tx:.4f}", f"{ty:.4f}", f"{out_angle:.8f}".rstrip("0").rstrip("."),
                      side, mpn, fp])
        audit.append(raw + [origin, turn, round(sx, 6), round(sy, 6), face,
                            round(-tx if bottom else tx, 6), round(ty, 6)])
    if not draft:
        raise ValueError("no assembly placements")
    dest.mkdir(parents=True, exist_ok=False)
    report = dest / "review.csv"
    candidate = dest / "candidate_cpl.csv"
    for path, headings, rows in (
        (report, ["Designator", "Role", "Footprint", "MPN", "Side", "X_mm", "Y_mm",
                  "Altium_deg", "Rule", "Turn_deg", "Board_dx_mm", "Board_dy_mm",
                  "Face_deg", "Face_X_mm", "Face_Y_mm"], audit),
        (candidate, ["Designator", "Mid X (mm)", "Mid Y (mm)", "Rotation", "Layer",
                     "MPN", "Footprint"], draft),
    ):
        with path.open("x", encoding="utf-8", newline="") as stream:
            writer = csv.writer(stream)
            writer.writerow(headings)
            writer.writerows([text_cell(v) for v in row] for row in rows)
    return {"ok": True, "assembler": profile["assembler"], "board": source.name,
            "file_angles": frame, "placed": len(draft), "rotation_changes": turns,
            "centre_changes": shifts, "review_path": str(report), "draft_path": str(candidate),
            "hand": [r[0] for r in audit if r[1] == "hand"],
            "omitted": [r[0] for r in audit if r[1] == "omit"],
            "review_required": True,
            "note": "Check the assembler import against review.csv before release."}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("pick_place_csv")
    parser.add_argument("profile_json")
    parser.add_argument("output_dir")
    result = prepare_cpl(**vars(parser.parse_args()))
    print(json.dumps(result, indent=2))
    return 0 if result["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
