# SPDX-License-Identifier: Apache-2.0
# Copyright (c) 2026 George Saliba <george.saliba@salitronic.com>
"""Compare saved Altium HTML batch DRC reports without opening a board.

The detail text carries the objects, layers, nets (when reported) and
positions. The hyperlink is an absolute view rectangle. Its margins can
change even when the violation stays at exactly the same coordinates.
"""
from __future__ import annotations

import re
from collections import Counter, defaultdict
from dataclasses import dataclass
from pathlib import Path, PureWindowsPath

from ..units import MILS_PER_MM
from .drc_report import _text, read_drc_report

_RULE = re.compile(r'<th\b[^>]*\bclass="rule"[^>]*>(.*?)</th>', re.I | re.S)
_ROW = re.compile(r'<td\b[^>]*\bclass="column1"[^>]*>(.*?)</td>', re.I | re.S)
_BOARD = re.compile(r'>\s*Filename:\s*</td>.*?class="front_matter_column3"[^>]*>'
                    r'(.*?)</td>', re.I | re.S)
_LOCATION = re.compile(r'Location([12]\.[XY])=([-+]?\d+(?:\.\d+)?)(mil|mm)', re.I)
_POINT = re.compile(r'\(\s*[-+.\d]+(?:mm|mil),\s*[-+.\d]+(?:mm|mil)\)', re.I)
_UNROUTED = re.compile(r'^Un-?Routed Net Constraint:\s*Net (.+?) Between ', re.I)
_LAYERS = re.compile(r'\b(?:on|from|to) (.+?)(?= (?:to |Actual |Location |'
                     r'Pad/Via |Silk |And |\[)|$)')
_NETS = re.compile(r'\bNet (.+?)(?= Between | And Net | Length:|$)')


def _zoom(cell: str) -> tuple | None:
    # Never follow dxpprocess links. A relative view cannot drive obj_zoom.
    start = cell.find("Location1.")
    if start < 0:
        return None
    link = cell[start:cell.find('"', start)]
    if "absolute=true" not in link.lower():
        return None
    coords = {k.upper(): float(v) * (MILS_PER_MM if unit.lower() == "mm" else 1)
              for k, v, unit in _LOCATION.findall(link)}
    if len(coords) != 4:
        return None
    x1, x2 = sorted((coords["1.X"], coords["2.X"]))
    y1, y2 = sorted((coords["1.Y"], coords["2.Y"]))
    return x1, y1, x2, y2


def _objects(message: str) -> list[str]:
    body = message.partition(": ")[2] or message
    if "Between " in body:
        body = body.split("Between ", 1)[1]
    return body.split(" Location :", 1)[0].split(" And ", 1)


@dataclass(frozen=True)
class _Violation:
    rule: str
    message: str
    zoom: tuple | None

    def key(self) -> tuple:
        # Keep spaces within net names, measured gaps and explicit locations.
        msg = self.message
        prefix, sep, body = msg.partition(" Between ")
        if sep:
            pair, loc, tail = body.partition(" Location :")
            if pair.count(" And ") == 1:
                msg = prefix + sep + " And ".join(sorted(pair.split(" And "))) + loc + tail
        return self.rule, msg, None if _POINT.search(msg) else self.zoom

    def endpoints(self):
        match = _UNROUTED.match(self.message)
        if match:
            for obj in _objects(self.message):
                if _POINT.search(obj):
                    yield self.rule, match[1], obj

    def detail(self, status: str, pairing: str | None) -> dict:
        objects = _objects(self.message)
        result = {
            "status": status, "rule": self.rule, "message": self.message,
            "objects": objects,
            "nets": list(dict.fromkeys(_NETS.findall(self.message.partition(": ")[2]))),
            "layers": list(dict.fromkeys(layer for obj in objects
                                         for layer in _LAYERS.findall(obj))),
            "zoom_mils": list(self.zoom) if self.zoom else None,
            "classification": "possible_repairing" if pairing else
                              "suspected_new" if status == "added" else "removed",
        }
        if self.zoom:
            x1, y1, x2, y2 = self.zoom
            result.update(x_mils=(x1 + x2) / 2, y_mils=(y1 + y2) / 2)
        if pairing:
            result["paired_message"] = pairing
        return result


@dataclass
class _Report:
    info: dict
    rules: Counter | None
    rows: dict[tuple, list[_Violation]]
    counts: Counter


def _read(path: str, side: str, warnings: list[str]) -> _Report:
    file = Path(path)
    if file.suffix.lower() not in (".html", ".htm"):
        raise ValueError("Expected an Altium HTML batch DRC report (.html or .htm)")
    initial = file.stat()
    summary = read_drc_report(path)
    if summary is None:
        raise ValueError(f"{side}: cannot read an Altium DRC summary in {file}")
    raw = file.read_bytes()
    try:
        page = raw.decode("utf-8-sig")
    except UnicodeDecodeError:
        # Legacy Altium reports can contain ANSI board and component names.
        page = raw.decode("cp1252", errors="replace")
    del raw
    board = _BOARD.search(page)
    total = summary["counts"]["rule_violations"]
    rules = summary["rules"]
    listed = Counter(r["rule"] for r in rules) if rules is not None else None
    expected = Counter()
    for r in rules or []:
        expected[r["rule"]] += r["violations"]

    rows = defaultdict(list)
    counts = Counter()
    for header in _RULE.finditer(page):
        rule = _text(header[1])
        end = page.find("</table>", header.end())
        if end == -1:
            end = len(page)
        for cell in _ROW.finditer(page, header.end(), end):
            message = _text(cell[1])
            if not message:
                continue
            violation = _Violation(rule, message, _zoom(cell[1]))
            rows[violation.key()].append(violation)
            counts[rule] += 1

    problems = []
    final = file.stat()
    if (initial.st_size, initial.st_mtime_ns) != (final.st_size, final.st_mtime_ns):
        problems.append("report changed during the read")
    if not page[-128:].rstrip().lower().endswith("</html>"):
        problems.append("missing end of HTML")
    if "\ufffd" in page:
        problems.append("undecodable characters")
    if summary["stopped_at_limit"]:
        problems.append("DRC stopped at its violation limit")
    if rules is None:
        problems.append("unreadable rule summary")
    elif summary.get("rules_total") != total or not summary.get("rules_add_up"):
        problems.append("inconsistent rule totals")
    elif counts != expected:
        problems.append("detail counts disagree with the rule summary")
    if sum(counts.values()) != total:
        problems.append("detail count differs from the reported total")
    if problems:
        warnings.append(f"{side}: incomplete report ({', '.join(problems)})")
    info = {"board": _text(board[1]) if board else None,
            "total": total, "parsed": sum(counts.values()),
            "complete": not problems, "stopped_at_limit": summary["stopped_at_limit"]}
    return _Report(info, listed, rows, counts)


def _excess(source: _Report, other: _Report) -> list[_Violation]:
    # A missing occurrence of a repeated violation still counts as a change.
    return [v for k, group in source.rows.items() for v in group[len(other.rows.get(k, ())):]]


def _pairings(added: list[_Violation], removed: list[_Violation]) -> tuple[dict, dict]:
    """Only suggest reranked unrouted pairs sharing an exact endpoint.

    A common net by itself (especially GND) is weak evidence. Retain both
    rows in the raw counts. Never treat a guess as a connectivity verdict.
    """
    def endpoint_index(rows):
        index = defaultdict(set)
        for i, row in enumerate(rows):
            for key in row.endpoints():
                index[key].add(i)
        return index

    def unique_match(row, index):
        candidates = set()
        for key in row.endpoints():
            candidates.update(index.get(key, ()))
        return candidates.pop() if len(candidates) == 1 else None

    old_index, new_index = endpoint_index(removed), endpoint_index(added)
    forward, reverse = {}, {}
    for j, row in enumerate(added):
        i = unique_match(row, old_index)
        if i is not None and unique_match(removed[i], new_index) == j:
            forward[j] = removed[i].message
            reverse[i] = row.message
    return forward, reverse


def compare_reports(before: str, after: str, *, offset: int = 0, limit: int = 50) -> dict:
    """Compare two saved HTML reports and page the resulting detail rows.

    Counts always cover all parsed details. Added rows precede removed rows.
    possible_repairings counts changes to unrouted endpoint pairings.
    Inspect complete, same_rules and warnings before drawing conclusions.
    A report names only the nets that Altium printed.
    """
    if type(offset) is not int or offset < 0 or type(limit) is not int or limit < 1:
        raise ValueError("offset must be a non-negative integer and limit a positive integer")
    warnings = []
    old = _read(before, "before", warnings)
    new = _read(after, "after", warnings)
    same = None if old.rules is None or new.rules is None else old.rules == new.rules
    if same is False:
        warnings.append("Different rule sets: changes can reflect changed checks or scopes.")
    if old.info["board"] and new.info["board"]:
        if PureWindowsPath(old.info["board"]) != PureWindowsPath(new.info["board"]):
            warnings.append("Different board filenames or paths. Verify the board revisions.")
    added, removed = _excess(new, old), _excess(old, new)
    paired_new, paired_old = _pairings(added, removed)
    gains = Counter(row.rule for row in added)
    losses = Counter(row.rule for row in removed)
    rules = sorted(set(old.rules or ()) | set(new.rules or ()) |
                   old.counts.keys() | new.counts.keys())
    by_rule = [{"rule": rule, "before": old.counts[rule], "after": new.counts[rule],
                "added": gains[rule], "removed": losses[rule],
                "delta": gains[rule] - losses[rule]} for rule in rules]
    changes = []
    for status, rows, paired, start in (("added", added, paired_new, 0),
                                        ("removed", removed, paired_old, len(added))):
        for i in range(max(0, offset - start), min(len(rows), offset + limit - start)):
            changes.append(rows[i].detail(status, paired.get(i)))
    return {
        "before": old.info, "after": new.info, "warnings": warnings, "same_rules": same,
        "complete": old.info["complete"] and new.info["complete"],
        "added": len(added), "removed": len(removed), "delta": len(added) - len(removed),
        "unchanged": old.info["parsed"] - len(removed), "by_rule": by_rule,
        "possible_repairings": len(paired_new), "suspected_new": len(added) - len(paired_new),
        "offset": offset, "limit": limit, "changes": changes,
        "more": offset + limit < len(added) + len(removed),
    }
