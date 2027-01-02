# SPDX-License-Identifier: Apache-2.0
# Copyright (c) 2026 George Saliba <george.saliba@salitronic.com>
"""Offline Altium command statistics. Never retain reply bodies in the report."""
from __future__ import annotations

import json
import re
import sys
from collections import Counter, defaultdict
from pathlib import Path
from statistics import median
from typing import Iterable

# The fifth field is Delphi Length(ResponseContent), not the file size.
# A reply prefix can contain commas and usually ends in the middle of JSON.
COMMAND_LINE = re.compile(
    r"^(?P<ts>\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}\.\d{3}),"
    r"(?P<dur>\d{1,10}),(?P<cmd>[^,]+),(?P<tag>[^,]+),"
    r"(?P<bytes>\d{1,10}),(?P<payload>.*)$"
)
_PHASES = re.compile(r"\tphase_ms=(\d{1,10})/(\d{1,10})/(\d{1,10})$")
_SESSION = re.compile(r"^[\d .:-]+,0,_session_start,version=([\w.-]+),")
_CODE = re.compile(r'"error"\s*:\s*\{\s*"code"\s*:\s*"([\w.-]+)"')
_SECTION = re.compile(r'"data"\s*:\s*\{\s*"section"\s*:\s*"(\w+)"')
_ID = re.compile(r'"id"\s*:\s*"([^"\\]+)"')
_SUCCESS = re.compile(r'"success"\s*:\s*(true|false)\b')
_SOLVER = re.compile(r'"(solve_ms|apply_ms)"\s*:\s*(\d{1,10})(?=\s*[,}])')
_LAYOUT = re.compile(
    r"layout_read mode=(kept|script|text) total_us=(\d{1,16}) stamp_us=(\d{1,16}) "
    r"fetch_us=(\d{1,16}) verify_us=(\d{1,16}) local_us=(\d{1,16}) "
    r"pads=(\d{1,10}) tracks=(\d{1,10}) vias=(\d{1,10})$"
)


def split_phases(payload: str) -> tuple[str, dict[str, int]]:
    """Keep the original reply prefix intact on old and new log rows."""
    m = _PHASES.search(payload)
    if not m:
        return payload, {}
    return payload[:m.start()], {"setup_ms": int(m[1]), "handler_ms": int(m[2]),
                                 "write_ms": int(m[3])}


def failed(tag: str, payload: str) -> bool:
    # The envelope comes before data. A nested result may have its own success.
    success = _SUCCESS.search(payload)
    return tag.strip() in ("ERR", "EXCEPTION", "EMPTY") or bool(success and success[1] == "false")


def _stats(values: list[int] | list[float]) -> dict:
    values.sort()
    n = len(values)
    return {"count": n, "total_ms": sum(values), "median_ms": median(values),
            "p95_ms": values[(95 * n - 1) // 100], "max_ms": values[-1]}


def summarize(lines: Iterable[str], prefix: str = "") -> dict:
    durations = defaultdict(list)
    phases = defaultdict(lambda: defaultdict(list))
    sections = defaultdict(lambda: defaultdict(list))
    errors = defaultdict(Counter)
    version = "unknown"
    versions = Counter()
    chars = defaultdict(int)
    layout_reads = defaultdict(lambda: defaultdict(list))
    objects = defaultdict(Counter)
    for line in lines:
        raw = line.strip().lstrip("\ufeff")
        if session := _SESSION.match(raw):
            version = session[1]
            continue
        if ",0,_session_end," in raw[:48]:
            version = "unknown"
            continue
        m = COMMAND_LINE.match(raw)
        if not m:
            # Server logs time whole board reads, which may contain many
            # Pascal calls. Keep them out of the Altium command totals.
            if not prefix and (read := _LAYOUT.search(raw)):
                mode = read[1]
                for i, key in enumerate(("total", "stamp", "fetch", "verify", "local"), 2):
                    layout_reads[mode][key].append(int(read[i]) / 1000)
                for i, key in enumerate(("pads", "tracks", "vias"), 7):
                    objects[mode][key] += int(read[i])
            continue
        if m["cmd"].startswith("_"):
            continue
        cmd = m["cmd"].strip()
        payload, sample = split_phases(m["payload"])
        if prefix:
            request_id = _ID.search(payload.partition('"data"')[0])
            if not request_id or not request_id[1].startswith(prefix):
                continue
        duration = int(m["dur"])
        durations[cmd].append(duration)
        versions[version] += 1
        if failed(m["tag"], payload):
            code = _CODE.search(payload)
            errors[cmd][code[1] if code else "unknown"] += 1
        if cmd == "pcb.get_layout_model" and (section := _SECTION.search(payload)):
            sections[cmd][section[1]].append(duration)
        chars[cmd] += int(m["bytes"])
        if sample:
            remainder = duration - sum(sample.values())
            if remainder >= 0:
                sample["other_ms"] = remainder
            else:
                sample.clear()  # Inconsistent timers. Keep only the total.
        if cmd == "pcb.compute_impedance":
            # The solver is inside the handler. Negative means "not run".
            sample.update({name: int(ms) for name, ms in _SOLVER.findall(payload)})
        for name, ms in sample.items():
            phases[cmd][name].append(ms)
    rows = [{"command": cmd, **_stats(values), "errors": sum(errors[cmd].values()),
             "error_codes": dict(errors[cmd]),
             "response_chars": chars[cmd],
             "sections": {k: _stats(v) for k, v in sections[cmd].items()},
             "phases": {k: _stats(v) for k, v in phases[cmd].items()}}
            for cmd, values in durations.items()]
    rows.sort(key=lambda row: (-row["total_ms"], row["command"]))
    return {"count": sum(map(len, durations.values())), "errors": sum(r["errors"] for r in rows),
            "script_versions": dict(versions),
            "layout_reads": {mode: {"objects": dict(objects[mode]),
                                    **{k: _stats(v) for k, v in samples.items()}}
                             for mode, samples in layout_reads.items()},
            "total_ms": sum(r["total_ms"] for r in rows), "commands": rows}


def report(path: Path, prefix: str, as_json: bool) -> int:
    try:
        with path.open(encoding="utf-8-sig", errors="replace") as stream:
            result = summarize(stream, prefix)
    except OSError as exc:
        print(f"Cannot read activity log: {exc}", file=sys.stderr)
        return 1
    if as_json:
        print(json.dumps(result, indent=2))
        return 0
    for mode, samples in result["layout_reads"].items():
        counts = ", ".join(f"{key}={value}" for key, value in samples["objects"].items())
        print(f"Board read ({mode}), n={samples['total']['count']}, {counts}")
        for key in ("total", "stamp", "fetch", "verify", "local"):
            print(f"    {key} {samples[key]['total_ms']:.3f} ms, "
                  f"median {samples[key]['median_ms']:.3f} ms")
    if result["layout_reads"] and not result["count"]:
        return 0
    print(f"Calls {result['count']}, errors {result['errors']}, {result['total_ms']} ms in Altium")
    for version, count in result["script_versions"].items():
        print(f"Script {version} (n={count})")
    print(" Calls Errors   Total ms    Median       P95       Max  Command")
    for row in result["commands"]:
        print(f"{row['count']:6} {row['errors']:6} {row['total_ms']:10} "
              f"{row['median_ms']:9g} {row['p95_ms']:9} {row['max_ms']:9}  {row['command']}")
        if row["phases"]:
            print("    " + "  ".join(f"{key}={s['total_ms']} (n={s['count']})"
                                     for key, s in row["phases"].items()))
        for name, section in row["sections"].items():
            print(f"    {name} {section['total_ms']} ms (n={section['count']})")
        for code, count in row["error_codes"].items():
            print(f"    {code} (n={count})")
    return 0
