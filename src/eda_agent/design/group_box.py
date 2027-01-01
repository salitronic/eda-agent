# SPDX-License-Identifier: Apache-2.0
# Copyright (c) 2026 George Saliba <george.saliba@salitronic.com>
"""Schematic circuit group-box geometry, style inference, and creation helpers.

Pure Python helpers shared by the ``sch_place_group_box`` MCP tool and
the ``design_audit_schematic`` group-box border check. No live Altium
dependency: all inputs are plain ``obj_query`` row dicts.
"""

from __future__ import annotations

from collections import Counter
from dataclasses import dataclass
from typing import Any, Iterable, Optional


LINE_STYLE_MAP: dict[str, int] = {
    "solid": 0,
    "dashed": 1,
    "dotted": 2,
    "dash_dot": 3,
}
LINE_STYLE_NAMES: dict[int, str] = {v: k for k, v in LINE_STYLE_MAP.items()}

# Minimum outline size for a non-solid eRectangle to qualify as a
# functional circuit group box rather than a small symbol or note frame.
GROUP_BOX_MIN_WIDTH_MILS = 800
GROUP_BOX_MIN_HEIGHT_MILS = 500

# Default layout geometry for newly created group boxes (mils).
DEFAULT_PADDING_MILS = 250.0
DEFAULT_TITLE_HEADROOM_MILS = 250.0
TITLE_INSET_X_MILS = 80.0
TITLE_INSET_TOP_MILS = 195.0

# Search window inside the top-left corner of a group box to associate
# an existing eLabel as that box's header title.
_TITLE_SEARCH_X_MILS = 600.0
_TITLE_SEARCH_TOP_MILS = 400.0

# Endpoint proximity (mils) used to attach wire stubs and power/net
# ports belonging to a requested set of component designators.
_ATTACH_TOL_MILS = 35.0
_DEFAULT_PORT_HALF_MILS = 150.0


@dataclass(frozen=True)
class GroupBox:
    """A decorative outline rectangle grouping a functional schematic block."""

    sheet: str
    x1: int
    y1: int
    x2: int
    y2: int
    line_style: Optional[int] = 1   # None: the rectangle gave none
    line_width: int = 1
    color: int = 0
    title: str = ""
    title_font_id: int = 0
    title_color: int = 0

    @property
    def label(self) -> str:
        return self.title or f"box@{self.x1},{self.y1}"


def _to_float(value: Any) -> Optional[float]:
    if value in (None, ""):
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def _to_int(value: Any, default: int = 0) -> int:
    f = _to_float(value)
    return default if f is None else int(round(f))


def _is_true(value: Any) -> bool:
    if isinstance(value, bool):
        return value
    return str(value or "").strip().lower() in ("true", "1", "yes")


def _rect_from_row(row: dict[str, Any]) -> Optional[tuple[float, float, float, float]]:
    """Read normalized (x1, y1, x2, y2) from Corner/Location or BoundingRectangle."""
    lx = _to_float(row.get("Location.X"))
    ly = _to_float(row.get("Location.Y"))
    cx = _to_float(row.get("Corner.X"))
    cy = _to_float(row.get("Corner.Y"))
    if lx is not None and ly is not None and cx is not None and cy is not None:
        return (min(lx, cx), min(ly, cy), max(lx, cx), max(ly, cy))

    bx1 = _to_float(row.get("BoundingRectangle.X1"))
    by1 = _to_float(row.get("BoundingRectangle.Y1"))
    bx2 = _to_float(row.get("BoundingRectangle.X2"))
    by2 = _to_float(row.get("BoundingRectangle.Y2"))
    if bx1 is not None and by1 is not None and bx2 is not None and by2 is not None:
        return (min(bx1, bx2), min(by1, by2), max(bx1, bx2), max(by1, by2))
    return None


def extract_group_boxes(
    rect_rows: Iterable[dict[str, Any]],
    label_rows: Iterable[dict[str, Any]] = (),
    sheet: str = "",
    *,
    require_non_solid_style: bool = False,
) -> list[GroupBox]:
    """Identify decorative circuit group boxes from sheet eRectangle + eLabel rows.

    Filled rectangles (``IsSolid=true``) and rectangles smaller than
    ``GROUP_BOX_MIN_WIDTH_MILS x GROUP_BOX_MIN_HEIGHT_MILS`` are ignored.
    When ``require_non_solid_style`` is True, only dashed/dotted/dash-dot
    outlines (``LineStyle != 0``) are returned so solid sheet frames or
    unfilled symbol graphics do not false-positive in audits.
    """
    labels: list[tuple[str, float, float, int, int]] = []
    for row in label_rows:
        txt = str(row.get("Text") or "").strip()
        lx = _to_float(row.get("Location.X"))
        ly = _to_float(row.get("Location.Y"))
        if not txt or lx is None or ly is None:
            continue
        labels.append((
            txt, lx, ly,
            _to_int(row.get("FontId"), 0),
            _to_int(row.get("Color"), 0),
        ))

    out: list[GroupBox] = []
    for row in rect_rows:
        if _is_true(row.get("IsSolid")):
            continue
        bounds = _rect_from_row(row)
        if bounds is None:
            continue
        rx1, ry1, rx2, ry2 = bounds
        if (rx2 - rx1) < GROUP_BOX_MIN_WIDTH_MILS or (ry2 - ry1) < GROUP_BOX_MIN_HEIGHT_MILS:
            continue
        # Not read on a rectangle before Altium 25: unknown, not solid.
        style = row.get("LineStyle")
        line_style = None if style in (None, "") else _to_int(style, 0)
        if require_non_solid_style and not line_style:
            continue
        line_width = _to_int(row.get("LineWidth"), 1)
        color = _to_int(row.get("Color"), 0)

        # Match a header label sitting inside the upper-left corner of the box.
        best_label: Optional[tuple[str, float, float, int, int]] = None
        for cand in labels:
            _, lx, ly, _, _ = cand
            if (
                rx1 <= lx <= rx1 + _TITLE_SEARCH_X_MILS
                and ry2 - _TITLE_SEARCH_TOP_MILS <= ly <= ry2
            ):
                if best_label is None or (ly, -lx) > (best_label[2], -best_label[1]):
                    best_label = cand

        out.append(
            GroupBox(
                sheet=sheet,
                x1=int(round(rx1)),
                y1=int(round(ry1)),
                x2=int(round(rx2)),
                y2=int(round(ry2)),
                line_style=line_style,
                line_width=line_width,
                color=color,
                title=best_label[0] if best_label else "",
                title_font_id=best_label[3] if best_label else 0,
                title_color=best_label[4] if best_label else color,
            )
        )
    return out


def infer_sheet_box_style(boxes: Iterable[GroupBox]) -> dict[str, Any]:
    """Infer the sheet's dominant group-box style from existing boxes."""
    box_list = list(boxes)
    if not box_list:
        return {
            "line_style": 1,
            "line_width": 1,
            "color": 0,
            "title_font_id": 1,
            "title_color": 0,
            "matched_sheet": False,
        }
    preferred = ([b for b in box_list if b.line_style]
                 or [b for b in box_list if b.line_style is None] or box_list)
    style_counts = Counter((b.line_style, b.line_width, b.color) for b in preferred)
    line_style, line_width, color = style_counts.most_common(1)[0][0]
    if line_style is None:
        line_style = 1

    titled = [b for b in preferred if b.title_font_id > 0]
    if titled:
        font_counts = Counter((b.title_font_id, b.title_color) for b in titled)
        title_font_id, title_color = font_counts.most_common(1)[0][0]
    else:
        title_font_id, title_color = 1, color

    return {
        "line_style": line_style,
        "line_width": line_width,
        "color": color,
        "title_font_id": title_font_id,
        "title_color": title_color,
        "matched_sheet": True,
    }


def _point_near_rect(
    px: float, py: float,
    rect: tuple[float, float, float, float],
    tol: float = _ATTACH_TOL_MILS,
) -> bool:
    return (
        rect[0] - tol <= px <= rect[2] + tol
        and rect[1] - tol <= py <= rect[3] + tol
    )


def _expand_union(
    union: Optional[list[float]],
    x1: float, y1: float, x2: float, y2: float,
) -> list[float]:
    rx1, rx2 = (x1, x2) if x1 <= x2 else (x2, x1)
    ry1, ry2 = (y1, y2) if y1 <= y2 else (y2, y1)
    if union is None:
        return [rx1, ry1, rx2, ry2]
    union[0] = min(union[0], rx1)
    union[1] = min(union[1], ry1)
    union[2] = max(union[2], rx2)
    union[3] = max(union[3], ry2)
    return union


def _parse_visible_label_rects(raw: Any) -> list[tuple[float, float, float, float]]:
    text = str(raw or "").strip()
    if not text:
        return []
    out: list[tuple[float, float, float, float]] = []
    for entry in text.split("|"):
        if "@" not in entry:
            continue
        _, coords = entry.rsplit("@", 1)
        parts = coords.split(",")
        if len(parts) != 4:
            continue
        try:
            x1, y1, x2, y2 = (float(p) for p in parts)
        except ValueError:
            continue
        if x1 == x2 and y1 == y2:
            continue
        out.append((min(x1, x2), min(y1, y2), max(x1, x2), max(y1, y2)))
    return out


def compute_group_bounds(
    designators: Iterable[str],
    comp_rows: Iterable[dict[str, Any]],
    desig_rows: Iterable[dict[str, Any]] = (),
    wire_rows: Iterable[dict[str, Any]] = (),
    port_rows: Iterable[dict[str, Any]] = (),
    netlabel_rows: Iterable[dict[str, Any]] = (),
    *,
    padding_mils: float = DEFAULT_PADDING_MILS,
    title_headroom_mils: float = DEFAULT_TITLE_HEADROOM_MILS,
    has_title: bool = True,
) -> tuple[Optional[tuple[float, float, float, float]], list[str], list[str]]:
    """Compute a padded group-box rectangle enclosing ``designators``.

    Includes each matched component's bounding rectangle, its visible
    designator / child labels (when exposed), wire stubs attached to those
    components, and power ports / net labels sitting on those components
    or wire stubs.
    """
    requested = [str(d).strip() for d in designators if str(d).strip()]
    want_upper = {d.upper(): d for d in requested}
    if not want_upper:
        return None, [], []

    matched_rects: list[tuple[float, float, float, float]] = []
    found_upper: set[str] = set()
    union: Optional[list[float]] = None

    for row in comp_rows:
        ref = str(row.get("Designator.Text") or row.get("Designator") or "").strip()
        if not ref or ref.upper() not in want_upper:
            continue
        found_upper.add(ref.upper())
        rect = _rect_from_row(row)
        if rect is None:
            lx = _to_float(row.get("Location.X"))
            ly = _to_float(row.get("Location.Y"))
            if lx is not None and ly is not None:
                rect = (lx - 150.0, ly - 150.0, lx + 150.0, ly + 150.0)
        if rect is not None:
            matched_rects.append(rect)
            union = _expand_union(union, *rect)
        for lrect in _parse_visible_label_rects(row.get("VisibleLabels")):
            union = _expand_union(union, *lrect)

    found = [d for d in requested if d.upper() in found_upper]
    not_found = [d for d in requested if d.upper() not in found_upper]
    if union is None:
        return None, found, not_found

    # Visible designator text boxes for matched components.
    for row in desig_rows:
        if _is_true(row.get("IsHidden")):
            continue
        ref = str(row.get("Text") or "").strip()
        if ref.upper() not in found_upper:
            continue
        rect = _rect_from_row(row)
        if rect is not None:
            union = _expand_union(union, *rect)

    # 1-hop attached wire endpoints starting from matched component bodies.
    attached_pts: list[tuple[float, float]] = []
    for row in wire_rows:
        x1 = _to_float(row.get("Vertex.1.X"))
        y1 = _to_float(row.get("Vertex.1.Y"))
        x2 = _to_float(row.get("Vertex.2.X"))
        y2 = _to_float(row.get("Vertex.2.Y"))
        if None in (x1, y1, x2, y2):
            continue
        assert x1 is not None and y1 is not None and x2 is not None and y2 is not None
        end1_near = any(_point_near_rect(x1, y1, r) for r in matched_rects)
        end2_near = any(_point_near_rect(x2, y2, r) for r in matched_rects)
        if end1_near or end2_near:
            union = _expand_union(union, x1, y1, x2, y2)
            attached_pts.append((x1, y1))
            attached_pts.append((x2, y2))

    # Power ports and net labels attached to matched components or wire stubs.
    for row in (*port_rows, *netlabel_rows):
        lx = _to_float(row.get("Location.X"))
        ly = _to_float(row.get("Location.Y"))
        if lx is None or ly is None:
            continue
        near_comp = any(_point_near_rect(lx, ly, r) for r in matched_rects)
        near_wire = any(
            abs(lx - wx) <= _ATTACH_TOL_MILS and abs(ly - wy) <= _ATTACH_TOL_MILS
            for wx, wy in attached_pts
        )
        if not (near_comp or near_wire):
            continue
        rect = _rect_from_row(row)
        if rect is not None:
            union = _expand_union(union, *rect)
        else:
            union = _expand_union(
                union,
                lx - _DEFAULT_PORT_HALF_MILS,
                ly - _DEFAULT_PORT_HALF_MILS,
                lx + _DEFAULT_PORT_HALF_MILS,
                ly + _DEFAULT_PORT_HALF_MILS,
            )

    pad = max(0.0, float(padding_mils))
    top_extra = max(0.0, float(title_headroom_mils)) if has_title else 0.0
    box = (
        round(union[0] - pad, 2),
        round(union[1] - pad, 2),
        round(union[2] + pad, 2),
        round(union[3] + pad + top_extra, 2),
    )
    return box, found, not_found


def find_box_overlaps(
    candidate: tuple[float, float, float, float],
    existing: Iterable[GroupBox],
) -> list[dict[str, Any]]:
    """Return existing group boxes intersecting ``candidate`` by > 0 mils."""
    cx1, cy1, cx2, cy2 = (
        min(candidate[0], candidate[2]),
        min(candidate[1], candidate[3]),
        max(candidate[0], candidate[2]),
        max(candidate[1], candidate[3]),
    )
    hits: list[dict[str, Any]] = []
    for box in existing:
        x_ovl = min(cx2, float(box.x2)) - max(cx1, float(box.x1))
        y_ovl = min(cy2, float(box.y2)) - max(cy1, float(box.y1))
        ovl = min(x_ovl, y_ovl)
        if ovl > 0:
            hits.append({
                "title": box.label,
                "bbox": [box.x1, box.y1, box.x2, box.y2],
                "overlap_mils": int(round(ovl)),
            })
    return hits


def build_group_box_create_ops(
    x1: float,
    y1: float,
    x2: float,
    y2: float,
    *,
    line_style: int = 1,
    line_width: int = 1,
    color: int = 0,
    title: str = "",
    title_font_id: int = 1,
    title_color: int = 0,
) -> list[dict[str, str]]:
    """Build ``obj_batch_create`` operations for one labeled group box."""
    rx1, rx2 = (min(x1, x2), max(x1, x2))
    ry1, ry2 = (min(y1, y2), max(y1, y2))

    def _fmt(v: float) -> str:
        return str(int(round(v))) if abs(v - round(v)) < 1e-6 else f"{v:.2f}"

    rect_props = (
        f"Location.X={_fmt(rx1)}|Location.Y={_fmt(ry1)}"
        f"|Corner.X={_fmt(rx2)}|Corner.Y={_fmt(ry2)}"
        f"|LineStyle={int(line_style)}|LineWidth={int(line_width)}"
        f"|Color={int(color)}|IsSolid=false|Transparent=false"
    )
    ops: list[dict[str, str]] = [
        {"object_type": "eRectangle", "properties": rect_props}
    ]
    clean_title = title.replace("|", " ").replace(";", " ").strip()
    if clean_title:
        tx = rx1 + TITLE_INSET_X_MILS
        ty = ry2 - TITLE_INSET_TOP_MILS
        label_props = (
            f"Text={clean_title}"
            f"|Location.X={_fmt(tx)}|Location.Y={_fmt(ty)}"
            f"|FontId={int(title_font_id)}|Color={int(title_color)}"
        )
        ops.append({"object_type": "eLabel", "properties": label_props})
    return ops
