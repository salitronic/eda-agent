# SPDX-License-Identifier: Apache-2.0
# Copyright (c) 2026 George Saliba <george.saliba@salitronic.com>
"""What a DRC was checked against, and whether that is what was approved.

A DRC that finds nothing says the board meets its rules, not that the
rules are the ones the designer set. A clearance loosened from 6 mil to
2 mil, a rule switched out of DRC, a scope narrowed or a rule deleted
all make the same board pass. So every DRC reply carries the rule sheet
it ran under, a fingerprint of it, and its difference from the rules the
user approved (a file beside the board), and its verdict says "passed
under changed rules" rather than "pass" when they differ. Rule changes
made through the tools are logged beside it too.
"""
from __future__ import annotations

import datetime as _dt
import hashlib
import json
import re
from pathlib import Path
from typing import Any, Optional

from ..units import MILS_PER_MM

#: Fields that decide what a rule checks. The comment is left out: it
#: changes nothing about the check.
_FIELDS = ("descriptor", "scope_1", "scope_2", "priority", "enabled",
           "drc_enabled", "gap_mm", "net_scope", "from_schematic")

#: Fields older reads did not give. A sheet approved without one is not
#: changed by its appearing: ``not_recorded`` names it instead. The
#: fingerprint does move, so it differs from the approved one then.
_LATER_FIELDS = ("net_scope",)

BASELINE_SUFFIX = ".DrcRules.json"
LOG_SUFFIX = ".DrcRules.log.jsonl"


def sheet(rules: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """The rules as checked: name and the fields that decide the check."""
    out = []
    for r in rules or []:
        row = {"name": str(r.get("name", ""))}
        for f in _FIELDS:
            if f in r:
                row[f] = r[f]
        out.append(row)
    return sorted(out, key=lambda r: r["name"].lower())


def fingerprint(rules: list[dict[str, Any]]) -> str:
    """A short hash of the rule sheet; equal sheets, equal fingerprints."""
    text = json.dumps(sheet(rules), sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(text.encode("utf-8")).hexdigest()[:16]


def baseline_path(board_path: str) -> Optional[Path]:
    if not board_path:
        return None
    p = Path(board_path)
    return p.with_name(p.stem + BASELINE_SUFFIX)


def log_path(board_path: str) -> Optional[Path]:
    if not board_path:
        return None
    p = Path(board_path)
    return p.with_name(p.stem + LOG_SUFFIX)


def read_baseline(board_path: str) -> Optional[dict[str, Any]]:
    p = baseline_path(board_path)
    if p is None or not p.is_file():
        return None
    try:
        data = json.loads(p.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return data if isinstance(data, dict) and isinstance(data.get("rules"), list) else None


def write_baseline(board_path: str, rules: list[dict[str, Any]],
                   note: str = "") -> dict[str, Any]:
    p = baseline_path(board_path)
    if p is None:
        raise ValueError("no board path to keep the approved rules beside")
    data = {
        "board": str(board_path),
        "approved_at": _dt.datetime.now().isoformat(timespec="seconds"),
        "note": note,
        "fingerprint": fingerprint(rules),
        "rules": sheet(rules),
    }
    p.write_text(json.dumps(data, indent=1), encoding="utf-8")
    return {"baseline_path": str(p), "fingerprint": data["fingerprint"],
            "rules": len(data["rules"]), "approved_at": data["approved_at"]}


_VALUE = re.compile(r"([A-Za-z][\w ]*?)\s*=\s*(-?\d+(?:\.\d+)?)\s*(mil|mm|um|°|deg)?",
                    re.IGNORECASE)


def _values(descriptor: str) -> dict[str, float]:
    """Numbers a descriptor names (``Gap=10mil``), in mils."""
    out: dict[str, float] = {}
    for m in _VALUE.finditer(descriptor or ""):
        key = m.group(1).strip().lower()
        val = float(m.group(2))
        unit = (m.group(3) or "").lower()
        if unit == "mm":
            val = val * MILS_PER_MM
        elif unit == "um":
            val = val * MILS_PER_MM / 1000.0
        out[key] = round(val, 4)
    return out


def _direction(key: str, before: float, after: float) -> str:
    """'loosened', 'tightened' or 'changed' for one value of a rule."""
    if after == before:
        return "same"
    k = key.lower()
    if "pref" in k:
        return "changed"
    lower_is_looser = any(w in k for w in ("min", "gap", "clearance", "expansion",
                                           "width", "ring", "spacing", "distance"))
    higher_is_looser = "max" in k or "limit" in k or "tolerance" in k
    if "max" in k:
        lower_is_looser = False
    if lower_is_looser:
        return "loosened" if after < before else "tightened"
    if higher_is_looser:
        return "loosened" if after > before else "tightened"
    return "changed"


def diff(approved: list[dict[str, Any]], current: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Each rule added, removed or changed since the approved sheet.

    ``loosened`` is True where the change can only let more through
    (removed, switched off, a gap made smaller), None where it may
    (a new rule, a new scope or priority, a value with no known
    direction): those need a person to look. False where it is stricter.
    """
    a = {r["name"]: r for r in sheet(approved)}
    c = {r["name"]: r for r in sheet(current)}
    out: list[dict[str, Any]] = []
    for name in sorted(set(a) | set(c), key=str.lower):
        before, after = a.get(name), c.get(name)
        if before is None:
            out.append({"rule": name, "change": "added", "after": after,
                        "loosened": None})
            continue
        if after is None:
            out.append({"rule": name, "change": "removed", "before": before,
                        "loosened": True})
            continue
        for f in _FIELDS:
            bv, av = before.get(f), after.get(f)
            if bv == av or (f in _LATER_FIELDS and (f not in before or f not in after)):
                continue
            entry = {"rule": name, "change": f, "before": bv, "after": av}
            if f in ("enabled", "drc_enabled"):
                entry["loosened"] = bool(bv) and not bool(av)
            elif f == "net_scope":
                # From every pair of nets to some of them, or from different
                # nets to one net: pairs that were checked no longer are.
                entry["loosened"] = (True if bv == "any_net" or av == "same_net"
                                     else False if av == "any_net" else None)
            elif f == "gap_mm" and isinstance(bv, (int, float)) and isinstance(av, (int, float)):
                entry["loosened"] = av < bv
            elif f == "descriptor":
                bvals, avals = _values(str(bv)), _values(str(av))
                moves = {k: _direction(k, bvals[k], avals[k])
                         for k in bvals if k in avals and bvals[k] != avals[k]}
                entry["values"] = moves
                if any(m == "loosened" for m in moves.values()):
                    entry["loosened"] = True
                elif moves and all(m == "tightened" for m in moves.values()) \
                        and set(bvals) == set(avals):
                    entry["loosened"] = False
                else:
                    entry["loosened"] = None
            else:
                entry["loosened"] = None
            out.append(entry)
    return out


def not_recorded(approved: list[dict[str, Any]],
                 current: list[dict[str, Any]]) -> list[str]:
    """Fields a rule has in one of the two sheets only, so that a change in
    them is not seen: approved before they were read, or not readable now."""
    old = {r["name"]: r for r in sheet(approved)}
    return [f for f in _LATER_FIELDS
            if any(r["name"] in old and (f in r) != (f in old[r["name"]])
                   for r in sheet(current))]


#: Rule kinds Altium's batch check reports on, as their descriptors begin.
#: MEASURED on 26.12.2: each of these had a row in the report, violations or
#: not, on boards that had its Batch box ticked. Component Clearance, Net
#: Antennae, Silk to Silk and the drill pair rule were also seen unticked,
#: and then had none. Fanout, testpoint, mask expansion and the like never
#: had a row, so their absence says nothing. A kind missing here keeps the
#: plain reason.
BATCH_KINDS = frozenset({
    "board clearance constraint", "clearance constraint",
    "component clearance constraint", "height constraint",
    "hole size constraint", "hole to hole clearance", "length constraint",
    "matched lengths", "minimum annular ring", "minimum solder mask sliver",
    "modified polygon", "net antennae",
    "pads and vias to follow the drill pairs settings",
    "power plane connect rule", "routing topology rule",
    "short-circuit constraint", "silk to silk", "silk to solder mask",
    "un-routed net constraint", "width constraint",
})

NOT_IN_BATCH = ("on, but the batch check skips its kind: the kind's Batch box is not "
                "ticked in Tools > Design Rule Check")


def _norm(text: Any) -> str:
    return re.sub(r"\s+", " ", str(text or "")).strip().lower()


def _kind(descriptor: Any) -> str:
    return _norm(str(descriptor or "").split("(")[0])


def not_checked(rules: list[dict[str, Any]],
                report_rules: Optional[list[dict[str, Any]]],
                complete: bool = True) -> list[dict[str, Any]]:
    """Rules this DRC did not check, and why.

    A rule that is on, of a kind the batch check reports on, with no row of
    that kind in the report, belongs to a kind not ticked for the batch
    check: ``NOT_IN_BATCH``. Only a ``complete`` report can say so; one
    Altium cut short has rows missing for that reason instead.
    """
    # Altium's report names each rule it checked by its descriptor
    # (MEASURED: "Hole Size Constraint (Min=1mil) (Max=130mil) (All)"),
    # with a row for every rule checked, violations or not.
    listed, kinds = None, set()
    if report_rules is not None:
        listed = {_norm(r.get("rule", "")) for r in report_rules}
        kinds = {_kind(r.get("rule", "")) for r in report_rules}
    out = []
    for r in sheet(rules):
        if r.get("enabled") is False:
            out.append({"rule": r["name"], "why": "disabled"})
        elif r.get("drc_enabled") is False:
            out.append({"rule": r["name"], "why": "switched out of DRC"})
        elif listed is not None and _norm(r.get("descriptor")) not in listed:
            kind = _kind(r.get("descriptor"))
            # An empty report proves nothing about what was ticked.
            off = complete and listed and kind in BATCH_KINDS and kind not in kinds
            out.append({"rule": r["name"],
                        "why": NOT_IN_BATCH if off else "not in Altium's report"})
    return out


def not_in_batch(rules: list[dict[str, Any]],
                 unchecked: list[dict[str, Any]]) -> list[str]:
    """The kinds behind ``not_checked``'s ``NOT_IN_BATCH`` rows, each once,
    as Altium names them."""
    skipped = {u["rule"] for u in unchecked if u["why"] == NOT_IN_BATCH}
    return sorted({re.sub(r"\s+", " ", str(r.get("descriptor", "")).split("(")[0]).strip()
                   for r in rules if str(r.get("name", "")) in skipped})


def log_change(board_path: str, tool: str, args: dict[str, Any],
               changes: list[dict[str, Any]], session: str = "") -> None:
    """Append one rule change made through a tool to the board's log."""
    p = log_path(board_path)
    if p is None or not changes:
        return
    entry = {"at": _dt.datetime.now().isoformat(timespec="seconds"),
             "session": session, "tool": tool, "args": args,
             "changes": changes}
    try:
        with p.open("a", encoding="utf-8") as f:
            f.write(json.dumps(entry, default=str) + "\n")
    except OSError:
        pass


def read_log(board_path: str, since: str = "") -> list[dict[str, Any]]:
    p = log_path(board_path)
    if p is None or not p.is_file():
        return []
    out = []
    try:
        for line in p.read_text(encoding="utf-8").splitlines():
            try:
                e = json.loads(line)
            except ValueError:
                continue
            if not since or str(e.get("at", "")) >= since:
                out.append(e)
    except OSError:
        return []
    return out


def verdict(drc: dict[str, Any], baseline: Optional[dict[str, Any]],
            changes: list[dict[str, Any]]) -> tuple[str, str]:
    """One word for the result and the sentence that explains it."""
    if drc.get("drc_confirmed") is not True:
        return "not_run", "the DRC did not confirm it ran; no result"
    if drc.get("report_stopped_at_limit"):
        return "incomplete", "Altium stopped at its violation limit; the check is not complete"
    n = int(drc.get("violation_count") or 0)
    if n:
        loose = sum(1 for c in changes if c.get("loosened") is True)
        if baseline is not None and changes:
            return "fail", (f"{n} violation(s), under rules that differ from the approved "
                            f"ones ({loose} change(s) let more through): the count is not "
                            f"the count under the approved rules")
        return "fail", f"{n} violation(s)"
    waived = int((drc.get("report_counts") or {}).get("waived_violations") or 0)
    if baseline is None:
        return ("pass_unapproved_rules",
                "no violations, under rules nobody has approved yet: read rules.sheet, "
                "and approve it with pcb_drc_rules(action='approve') once the user has")
    if changes:
        loose = sum(1 for c in changes if c.get("loosened") is True)
        review = sum(1 for c in changes if c.get("loosened") is None)
        return ("pass_under_changed_rules",
                f"no violations, but the rules differ from the approved ones: "
                f"{loose} change(s) let more through, {review} need review "
                f"(rules.changes_since_approval)")
    if waived:
        return "pass_with_waivers", f"no violations under the approved rules; {waived} waived"
    return "pass", "no violations under the approved rules"


DETAILS = ("full", "summary")


def summarize(result: dict[str, Any]) -> None:
    """Cut an enriched DRC reply down to what a repeated run needs.

    The rule sheet is the bulk of a reply and rarely changes between two
    runs, so it is left out. What says which rules the run was under
    stays: the fingerprint, the difference from the approved set and the
    verdict. Altium's per-rule rows keep only the rules with violations.
    ``not_checked`` was worked out from every row before this runs.
    """
    rows = result.get("report_rules")
    if isinstance(rows, list):
        result["report_rules_checked"] = len(rows)
        result["report_rules"] = [r for r in rows
                                  if int(r.get("violations") or 0) > 0]
    section = result.get("rules")
    if not isinstance(section, dict) or not section.get("read"):
        return
    section.pop("sheet", None)
    section["sheet_omitted"] = True
    logged = section.pop("logged_changes_since_approval", None)
    if logged is not None:
        section["logged_changes_since_approval_count"] = len(logged)
    section["note"] = "rule sheet left out; read it with pcb_drc_rules(action='show')"
    why = result.get("verdict_reason")
    if isinstance(why, str):
        result["verdict_reason"] = why.replace(
            "read rules.sheet", "read the rules with pcb_drc_rules(action='show')")


async def enrich_drc(bridge, result: dict[str, Any], detail: str = "full") -> None:
    """Add to a batch DRC reply what Altium's report says, the rules it ran
    under, their difference from the approved ones, and the verdict.

    Every route that runs Altium's DRC goes through this, so none of them
    can report a pass without saying under which rules. ``detail``
    "summary" then leaves out the rule sheet (see ``summarize``).
    """
    await _enrich(bridge, result)
    if detail == "summary":
        summarize(result)


#: Pairs listed in a DRC reply; ``count`` is never cut.
PAD_PAIRS_LISTED = 100


async def pad_overlaps(bridge, board: str) -> dict[str, Any]:
    """Pads of different parts on one net that touch or overlap, which no
    rule of Altium's reports (``layout.audit.same_net_pad_overlaps``).

    ``checked`` is False with a ``reason`` when the pads could not be read:
    an unread board is never a count of 0.
    """
    from ..layout.audit import same_net_pad_overlaps
    from ..layout.read_altium import read_pads

    try:
        pads = await read_pads(bridge, board)
        found = same_net_pad_overlaps(pads)
    except Exception as exc:  # the DRC result stands; this part says it did not run
        return {"checked": False, "reason": f"the pads could not be checked: {exc}"}
    pairs = [{"a": f["a"], "b": f["b"], "net": f["net"], "layer": f["layer"],
              "x_mils": f["at"][0], "y_mils": f["at"][1]}
             for f in found[:PAD_PAIRS_LISTED]]
    return {"checked": True, "pads": len(pads), "count": len(found), "pairs": pairs}


async def _enrich(bridge, result: dict[str, Any]) -> None:
    from .drc_report import read_drc_report

    if result.get("drc_confirmed") is True and isinstance(result.get("report_path"), str):
        report = read_drc_report(result["report_path"])
        if report:
            result["report_counts"] = report["counts"]
            if report["rules"] is not None:
                result["report_rules"] = report["rules"]
                result["report_rules_add_up"] = report["rules_add_up"]
            result["report_stopped_at_limit"] = report["stopped_at_limit"]
            if report["stopped_at_limit"]:
                result["report_violation_limit"] = report["violation_limit"]
    try:
        got = await bridge.send_command_async("pcb.get_design_rules", {})
    except Exception as exc:  # the verdict must say the rules are unknown
        result["rules"] = {"read": False, "reason": f"could not read the rules: {exc}"}
        result["verdict"] = "rules_unknown"
        result["verdict_reason"] = "the rules this DRC ran under could not be read"
        return
    rules = (got or {}).get("rules") or []
    board = str(result.get("board_path") or (got or {}).get("board_path") or "")
    baseline = read_baseline(board)
    changes = diff(baseline["rules"], rules) if baseline else []
    unchecked = not_checked(rules, result.get("report_rules"),
                            complete=not result.get("report_stopped_at_limit"))
    skipped = not_in_batch(rules, unchecked)
    section: dict[str, Any] = {
        "read": True,
        "count": len(rules),
        "fingerprint": fingerprint(rules),
        "sheet": sheet(rules),
        "not_checked": unchecked,
        "not_in_batch": skipped,
        "approved": baseline is not None,
    }
    if baseline:
        section["approved_at"] = baseline.get("approved_at")
        section["approved_fingerprint"] = baseline.get("fingerprint")
        section["changes_since_approval"] = changes
        unsaid = not_recorded(baseline["rules"], rules)
        if unsaid:
            section["not_recorded_at_approval"] = unsaid
        section["logged_changes_since_approval"] = read_log(
            board, since=str(baseline.get("approved_at") or ""))
    else:
        section["baseline_path"] = str(baseline_path(board) or "")
    try:
        pours = await bridge.send_command_async("generic.query_objects", {
            "object_type": "ePolyObject", "properties": "Name,Net,Layer",
            "filter": "IgnoreViolations=true", "limit": "0"})
        section["pours_ignoring_violations"] = (pours or {}).get("objects", [])
    except Exception:  # unread is None, never an empty list that reads as none
        section["pours_ignoring_violations"] = None
    result["rules"] = section
    word, why = verdict(result, baseline, changes)
    unsaid = section.get("not_recorded_at_approval")
    if word.startswith("pass") and unsaid:
        why += (f"; not compared with the approved rules: {', '.join(unsaid)} "
                "(approve the rules again to record it)")
    if word.startswith("pass") and section["pours_ignoring_violations"]:
        why += (f"; {len(section['pours_ignoring_violations'])} pour(s) are set "
                "to ignore violations")
    if word.startswith("pass") and skipped:
        why += (f"; not checked, because the kind is not ticked for the batch check: "
                f"{', '.join(skipped)}")
    if result.get("drc_confirmed") is True:
        pads = result["same_net_pad_overlaps"] = await pad_overlaps(bridge, board)
        if pads.get("count"):
            why += (f"; {pads['count']} pair(s) of pads of two parts on one net touch or "
                    "overlap, which Altium does not report (same_net_pad_overlaps)")
    result["verdict"] = word
    result["verdict_reason"] = why


async def logged_rule_edit(bridge, tool: str, args: dict[str, Any], run) -> Any:
    """Run ``run()`` (an edit that can change design rules) and say what it
    changed: the rules are read before and after, every difference goes
    into the reply as ``rule_changes`` and into the board's rule log, so
    the next DRC lists it beside its verdict.
    """
    from ..bridge.altium_bridge import _SESSION_TAG

    try:
        before = await bridge.send_command_async("pcb.get_design_rules", {})
    except Exception:  # the edit still runs; only its log is lost, and the reply says so
        before = None
    result = await run()
    if before is None and isinstance(result, dict):
        result["rule_changes_unread"] = "the rules could not be read before the edit"
    if isinstance(before, dict) and isinstance(result, dict):
        try:
            after = await bridge.send_command_async("pcb.get_design_rules", {})
            changes = diff(before.get("rules") or [], after.get("rules") or [])
            board = str(after.get("board_path") or before.get("board_path") or "")
            log_change(board, tool, args, changes, session=_SESSION_TAG)
            result["rule_changes"] = changes
        except Exception as exc:
            result["rule_changes_unread"] = str(exc)
    return result


def is_rule_type(object_type: str) -> bool:
    """Whether a generic object type names design rules."""
    return str(object_type or "").strip().lower() in ("rule", "ruleobject", "erule", "eruleobject")
