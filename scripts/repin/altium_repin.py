#!/usr/bin/env python3
"""Match Altium output nets to existing copper and make verified batch payloads."""

import argparse
from collections import Counter, defaultdict
import json
from math import hypot, inf, isfinite
from pathlib import Path
import sys

TOL = 0.005  # mil
MM_PER_MIL = 0.0254


def read(path):
    data = Path(path).read_bytes()
    encoding = "utf-16" if data.startswith((b"\xff\xfe", b"\xfe\xff")) else "utf-8-sig"
    return json.loads(data.decode(encoding))


def result(obj):
    obj = obj.get("structuredContent", obj)
    return obj.get("result", obj)


def canonical(path):
    return str(path).replace("/", "\\").casefold()


def net(value):
    return "" if value in (None, "", "(no net)", "No Net") else value


def xy(row, suffix=""):
    return float(row["X" + suffix]), float(row["Y" + suffix])


def distance(a, b):
    return hypot(a[0] - b[0], a[1] - b[1])


def geometry(row):
    if "X1" in row:
        return "track", (xy(row, "1"), xy(row, "2")), float(row["Width"]) / 2
    return "via", (xy(row),), float(row["Size"]) / 2


def bounds(row):
    _, points, radius = geometry(row)
    xs, ys = zip(*points)
    return min(xs) - radius, min(ys) - radius, max(xs) + radius, max(ys) + radius


def object_box(obj):
    return tuple(float(obj[k]) for k in ("left", "bottom", "right", "top"))


def inside(pt, box):
    x, y = pt
    left, bottom, right, top = box
    return left - TOL <= x <= right + TOL and bottom - TOL <= y <= top + TOL


def copper_rows(group, index, pin):
    for obj in group["objects"]:
        kind = obj["kind"]
        if kind == "pad":
            continue
        if kind not in ("track", "via"):
            raise ValueError(f"{pin}: unsupported copper type {kind}")
        expected = object_box(obj)
        candidates = [
            row for row in index[kind, obj["layer"], net(obj["net"])]
            if all(abs(a - b) <= TOL for a, b in zip(bounds(row), expected))
        ]
        if len(candidates) != 1:
            raise ValueError(f"{pin}: {len(candidates)} exact matches for {kind} at {expected}")
        yield candidates[0]


def terminals(pad, group, rows):
    if not rows:
        return [(xy(pad), pad["Layer"])]
    tracks = []
    for row in rows:
        if "X1" in row:
            a, b = geometry(row)[1]
            if distance(a, b) > TOL:  # A zero-length join is not a second branch.
                tracks.extend([(a, row["Layer"]), (b, row["Layer"])])
    vias = [xy(row) for row in rows if "X1" not in row]
    boxes = [(object_box(obj), obj["layer"]) for obj in group["objects"] if obj["kind"] == "pad"]
    open_ends = [
        (p, layer) for p, layer in tracks
        if sum(l == layer and distance(p, q) <= TOL for q, l in tracks) == 1
        and all(distance(p, via) > TOL for via in vias)
        and not any((l == layer or l == "MultiLayer") and inside(p, box) for box, l in boxes)
    ]
    for via in vias:
        connected_layers = {layer for p, layer in tracks if distance(p, via) <= TOL}
        if len(connected_layers) <= 1 and not any(inside(via, box) for box, _ in boxes):
            open_ends.append((via, "Via"))
    return sorted(set(open_ends))


def minimum_assignment(cost):
    """Hungarian minimum-cost one-to-one assignment, O(n^3)."""
    n = len(cost)
    u, v = [0.0] * (n + 1), [0.0] * (n + 1)
    owner, previous = [0] * (n + 1), [0] * (n + 1)
    for row in range(1, n + 1):
        owner[0] = row
        best, used = [inf] * (n + 1), [False] * (n + 1)
        col = 0
        while True:
            used[col] = True
            source = owner[col]
            delta, following = inf, 0
            for target in range(1, n + 1):
                if used[target]:
                    continue
                reduced = cost[source - 1][target - 1] - u[source] - v[target]
                if reduced < best[target]:
                    best[target], previous[target] = reduced, col
                if best[target] < delta:
                    delta, following = best[target], target
            if not isfinite(delta):
                raise ValueError("No complete assignment within the specified constraints")
            for target in range(n + 1):
                if used[target]:
                    u[owner[target]] += delta
                    v[target] -= delta
                else:
                    best[target] -= delta
            col = following
            if not owner[col]:
                break
        while col:
            before = previous[col]
            owner[col] = owner[before]
            col = before
    chosen = [0] * n
    for col in range(1, n + 1):
        chosen[owner[col] - 1] = col - 1
    return chosen, sum(cost[row][col] for row, col in enumerate(chosen))


def best_gap(starts, stops, maximum, penalty):
    choices = []
    for start, a in starts:
        for stop, b in stops:
            gap = distance(start, stop) * MM_PER_MIL
            if gap <= maximum:
                transition = a != b and not ({a, b} & {"MultiLayer", "Via"})
                choices.append((gap + transition * penalty, gap, start, stop, a, b))
    return min(choices, default=None)


def crosses(a, b, c, d):
    def side(p, q, r):
        return (q[0] - p[0]) * (r[1] - p[1]) - (q[1] - p[1]) * (r[0] - p[0])
    return side(a, b, c) * side(a, b, d) < 0 and side(c, d, a) * side(c, d, b) < 0


def change(kind, selector, old, new):
    return {"object_type": kind, "selector": selector, "old_net": net(old), "new_net": net(new)}


def copper_change(row, new_net):
    if "X1" not in row:
        return change("eViaObject", f"X={row['X']}|Y={row['Y']}", row["Net"], new_net)
    keys = ("Layer", "BoundsLeft", "BoundsBottom", "X1", "Y1", "X2", "Y2")
    selector = "|".join(f"{key}={row[key]}" for key in keys if key in row)
    return change("eTrackObject", selector, row["Net"], new_net)


def export_rows(value, board):
    """Flatten obj_query batches, or accept already flattened rows."""
    if isinstance(value, list):
        for entry in value:
            yield from export_rows(entry, board)
        return
    value = result(value)
    if value.get("error"):
        raise ValueError(f"Altium read failed: {value['error']}")
    if value.get("length_units", "mil") != "mil":
        raise ValueError("Altium geometry must be captured in mil")
    if value.get("board_used") and canonical(value["board_used"]) != canonical(board):
        raise ValueError(f"Altium read used another board: {value['board_used']}")
    if "items" in value:
        yield from export_rows(value["items"], board)
    elif "objects" in value:
        yield from export_rows(value["objects"], board)
    else:
        yield value


def connected_groups(value):
    """Pair bulk pcb_connected_copper results with request-order pad names."""
    if isinstance(value, dict):
        return {pin: result(record) for pin, record in value.items()}
    groups = {}
    for batch in value:
        pins = batch["pads"]
        items = result(batch["response"])["items"]
        if len(items) != len(pins) or len(set(pins)) != len(pins) or set(pins) & groups.keys():
            raise ValueError("Invalid pad list for connected-copper batch")
        groups.update(zip(pins, items))
    return groups


def plan(manifest, proposal_only=False):
    board, drivers, targets = (manifest[key] for key in ("board", "drivers", "targets"))
    if not board or manifest.get("length_units") != "mil":
        raise ValueError("Set the full board path and length_units='mil'")
    if not drivers or len(drivers) != len(set(drivers)) or len(drivers) != len(targets):
        raise ValueError("List an equal number of distinct drivers and target nets")
    pads = {f"{p['Component']}.{p['Name']}": p for p in export_rows(manifest["pads"], board)}
    index = defaultdict(list)
    for item in export_rows(manifest["copper"], board):
        index[geometry(item)[0], item["Layer"], net(item["Net"])].append(item)
    groups = connected_groups(manifest["connected"])
    rows_by_pin = {}

    def branch(pin, required=True):
        group = groups.get(pin)
        if group is None:
            if required:
                raise ValueError(f"Missing pcb_connected_copper for {pin}")
            return [], [(xy(pads[pin]), pads[pin]["Layer"])]
        if group.get("length_units", "mil") != "mil":
            raise ValueError(f"Expected mil in the copper read for {pin}")
        if group.get("capped") or group.get("objects") is None:
            raise ValueError(f"Missing or truncated copper geometry at {pin}")
        if group.get("board_used") and canonical(group["board_used"]) != canonical(board):
            raise ValueError(f"Wrong board in the copper read for {pin}")
        if pin not in rows_by_pin:
            rows = list(copper_rows(group, index, pin))
            rows_by_pin[pin] = rows, terminals(pads[pin], group, rows)
        return rows_by_pin[pin]

    locked = manifest.get("locked", {})
    if set(locked) - set(drivers) or set(locked.values()) - set(targets):
        raise ValueError("Locked pairs must be members of the bank")
    maximum = float(manifest.get("max_gap_mm", inf))
    penalty = float(manifest.get("layer_penalty_mm", 0))
    if maximum <= 0 or penalty < 0:
        raise ValueError("Maximum gap must be positive and layer penalty non-negative")
    choices = []
    for pin in drivers:
        row = []
        for name, receiver in targets.items():
            if pads[receiver]["Net"] != name:
                raise ValueError(f"Receiver {receiver} does not carry {name}")
            edge = None
            if locked.get(pin, name) == name:
                if locked.get(pin) == pads[pin]["Net"] == name and any(
                    obj["kind"] == "pad" and net(obj["net"]) == name
                    and obj["layer"] == pads[receiver]["Layer"]
                    and inside(xy(pads[receiver]), object_box(obj))
                    for obj in groups[pin]["objects"]
                ):
                    at = xy(pads[receiver])
                    layer = pads[receiver]["Layer"]
                    edge = (0, 0, at, at, layer, layer)
                else:
                    edge = best_gap(branch(pin)[1], branch(receiver, False)[1], maximum, penalty)
            row.append(edge)
        choices.append(row)
    cost = [[edge[0] if edge else inf for edge in row] for row in choices]
    columns, total = minimum_assignment(cost)
    signals = list(targets)
    destinations = {pin: signals[col] for pin, col in zip(drivers, columns)}
    if not proposal_only:
        moves = manifest.get("relocations", {})
        if set(moves) & set(destinations):
            raise ValueError("Relocations must name separate output pads")
        destinations.update({pin: net(name) for pin, name in moves.items()})
        if set(destinations) & set(targets.values()):
            raise ValueError("Receiver pads must stay fixed")
        old = Counter(net(pads[pin]["Net"]) for pin in destinations)
        new = Counter(destinations.values())
        if old != new or any(count != 1 for name, count in new.items() if name):
            raise ValueError(f"Output net counts would change or contain duplicate drivers: {old} -> {new}")

        operations = []
        for pin, name in destinations.items():
            pad = pads[pin]
            previous_net = net(pad["Net"])
            if name == previous_net:
                continue
            rows, _ = branch(pin)
            group = groups[pin]
            if group["pads"] != 1 or {net(v) for v in group["nets"]} - {"", previous_net, name}:
                raise ValueError(f"{pin} touches other pads or nets: {group['nets']}; review this branch")
            if not pad.get("UniqueID"):
                raise ValueError(f"Missing PCB pad UniqueID at {pin}")
            operations.append(change("ePadObject", f"UniqueID={pad['UniqueID']}", previous_net, name))
            operations.extend(copper_change(row, name) for row in rows if net(row["Net"]) != name)
        if len({(op["object_type"], op["selector"]) for op in operations}) != len(operations):
            raise ValueError("An object is claimed by more than one output")
        if len(operations) > 200:
            raise ValueError("Split this plan into banks of at most 200 changed objects")

    report, lines = [], []
    for i, j in enumerate(columns):
        score, gap, a, b, la, lb = choices[i][j]
        other_cost = [row.copy() for row in cost]
        other_cost[i][j] = inf
        try:
            _, other = minimum_assignment(other_cost)
            margin = round(max(0, other - total), 4)
        except ValueError:
            margin = None
        pin = drivers[i]
        report.append({
            "pad": pin, "net": signals[j], "receiver": targets[signals[j]],
            "gap_mm": round(gap, 4), "score_mm": round(score, 4),
            "total_margin_if_excluded_mm": margin, "from_mil": a, "to_mil": b,
            "layers": [la, lb], "check_layer_transition": la != lb,
        })
        if la == lb:
            lines.append((pin, la, a, b))
    crossings = [[pin, other] for i, (pin, layer, a, b) in enumerate(lines)
                 for other, other_layer, c, d in lines[i+1:]
                 if layer == other_layer and crosses(a, b, c, d)]
    proposal = {
        "board": board, "assignment": report, "total_score_mm": round(total, 4),
        "possible_crossings": crossings,
    }
    if proposal_only:
        return proposal
    return {
        **proposal, "operations": operations,
        "expected_compiled_pins": [{"pad": p, "net": n} for p, n in destinations.items()]
                                  + [{"pad": p, "net": n} for n, p in targets.items()],
        "readback": {"length_units": "mil", "items": [
            {"object_type": op["object_type"], "filter": op["selector"], "properties": ["Net"]}
            for op in operations
        ]},
    }


def check_snapshot(plan_data, capture, field):
    active = result(capture["active"])
    if canonical(active.get("file_path", "")) != canonical(plan_data["board"]):
        raise ValueError(f"Wrong active document: {active.get('file_path')!r}")
    expected = plan_data["operations"]
    found = result(capture.get("readback", {})).get("items", [])
    if len(found) != len(expected):
        raise ValueError(f"Expected {len(expected)} results, received {len(found)}")
    for i, (actual, op) in enumerate(zip(found, expected), start=1):
        if actual.get("board_used") and canonical(actual["board_used"]) != canonical(plan_data["board"]):
            raise ValueError(f"Row {i}: readback came from another board")
        objects = actual.get("objects", [])
        label = f"Row {i} ({op['selector']})"
        if len(objects) != 1 or actual.get("count", len(objects)) != 1:
            raise ValueError(f"{label} did not match exactly one object")
        if "Net" not in objects[0] or net(objects[0]["Net"]) != op[field]:
            raise ValueError(f"{label} has a different net: {objects[0]} vs {op[field]!r}")


def check_schematic(plan_data, capture):
    if "schematic" not in capture:
        return None
    components = result(capture["schematic"])["components"]
    lookup = {f"{c['designator']}.{p['pin_number']}": p["net"]
              for c in components for p in c["pins"]}
    for row in plan_data["expected_compiled_pins"]:
        pin, wanted = row["pad"], row["net"]
        actual = lookup.get(pin)
        if wanted:
            valid = actual == wanted
        else:
            designator, number = pin.rsplit(".", 1)
            valid = actual in ("", f"Net{designator}_{number}")
        if not valid:
            raise ValueError(f"Schematic {pin}: {actual!r}, expected {wanted!r}")
    return len(plan_data["expected_compiled_pins"])



def bank_plan(m):
    """Select a safe whole-bank mapping, including at most one spare Q."""
    from copy import deepcopy
    m = deepcopy(m)
    pads = {p["Component"]+"."+p["Name"]: p for p in m["pads"]}
    groups = m["connected"]
    drivers = m["drivers"]
    if m.get("locked") or m.get("relocations"):
        raise ValueError("Use plan for fixed pairs and manual relocations")
    if len(set(drivers + m.get("spare", []))) != len(drivers + m.get("spare", [])):
        raise ValueError("Duplicate output")
    if any(net(pads[p]["Net"]) for p in m.get("spare", [])):
        raise ValueError("Spare already connected")
    spare = m.pop("spare", [])
    if len(spare) > 1:
        raise ValueError("Multiple spare outputs: choose the bank manually")
    # The connected-copper API sometimes returns mask instead of via bounds.
    # Require exactly one actual via at this centre, layer and net.
    vias = [v for v in m["copper"] if "X1" not in v]
    for pin, group in groups.items():
        if group.get("capped") or group.get("pads") != 1:
            raise ValueError(f"{pin}: ambiguous branch")
        for obj in group["objects"]:
            if obj["kind"] != "via":
                continue
            l,b,r,t = object_box(obj)
            hits = [v for v in vias if net(v["Net"]) == net(obj["net"]) and v["Layer"] == obj["layer"]
                    and distance(xy(v), ((l+r)/2,(b+t)/2)) <= TOL]
            if len(hits) != 1:
                raise ValueError(f"{pin}: ambiguous via")
            box = bounds(hits[0])
            margins = [box[0]-l, box[1]-b, r-box[2], t-box[3]]
            if max(margins)-min(margins)>TOL or min(margins)<-TOL or max(margins)>2+TOL:
                raise ValueError(f"{pin}: unexpected via expansion")
            obj.update(zip(("left","bottom","right","top"),box))
    # A short join entirely buried in the receiver pad is not an open end.
    for pin in m["targets"].values():
        g = groups[pin]
        box, = [object_box(o) for o in g["objects"] if o["kind"] == "pad"]
        if all(o["kind"] == "pad" or (o["kind"] == "track" and o["layer"] == pads[pin]["Layer"]
               and inside(object_box(o)[:2],box) and inside(object_box(o)[2:],box)) for o in g["objects"]):
            del groups[pin]
    if not drivers:
        return {"board":m["board"],"operations":[],"assignment":[],"expected_compiled_pins":[]}
    def solve(d, locks=None):
        data = dict(m, drivers=list(d), relocations={p:"" for p in drivers if p not in d},
                    locked=locks or {})
        return plan(data)
    original = solve(drivers, {p:pads[p]["Net"] for p in drivers})
    options = [solve(drivers)]
    for free in spare:
        for i,p in enumerate(drivers):
            # Do not abandon an existing route. Only a local breakout can become spare.
            if any(max(distance(xy(pads[p]),pt) for pt in (object_box(o)[:2],object_box(o)[2:])) > 85
                   for o in groups[p]["objects"] if o["kind"] != "pad"):
                continue
            options.append(solve(drivers[:i]+[free]+drivers[i+1:]))
    options.sort(key=lambda a:(a["total_score_mm"],len(a["operations"])))
    best = options[0]
    gain = round(original["total_score_mm"]-best["total_score_mm"],4)
    if gain < .1:
        best, gain = original, 0
    best["gain_mm"] = gain
    changed = [a for a in best["assignment"] if pads[a["pad"]]["Net"] != a["net"]]
    reasons = []
    if changed:
        if len(options)>1 and options[1]["total_score_mm"]-best["total_score_mm"]<.1:
            reasons.append("ambiguous spare")
        for a in changed:
            margin = a["total_margin_if_excluded_mm"]
            if a["gap_mm"]>2 or (a["check_layer_transition"] and "Via" not in a["layers"] and "MultiLayer" not in a["layers"]) or (margin is not None and margin<.1):
                reasons.append(a["pad"])
        if best["possible_crossings"]:
            reasons.append("crossings")
    best["review"] = reasons
    return best



def main():
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("bank-plan").add_argument("manifest")
    sub.add_parser("plan").add_argument("manifest")
    sub.add_parser("propose").add_argument("manifest")
    for name in ("prepare", "verify"):
        command = sub.add_parser(name)
        command.add_argument("plan")
        command.add_argument("capture")
    args = parser.parse_args()
    try:
        if args.command == "bank-plan":
            value = bank_plan(read(args.manifest))
        elif args.command in ("plan", "propose"):
            value = plan(read(args.manifest), proposal_only=args.command == "propose")
        else:
            data, capture = read(args.plan), read(args.capture)
            field = "old_net" if args.command == "prepare" else "new_net"
            check_snapshot(data, capture, field)
            if args.command == "prepare":
                value = {"scope": "active_doc", "length_units": "mil", "items": [
                    {"object_type": op["object_type"], "filter": op["selector"],
                     "set": [f"Net={op['new_net']}"]} for op in data["operations"]
                ]}
            else:
                value = {"verified": len(data["operations"]), "board": data["board"],
                         "verified_schematic_pins": check_schematic(data, capture)}
        print(json.dumps(value, indent=2))
    except (ValueError, KeyError, OSError, TypeError) as exc:
        print(f"altium_repin: {exc}", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
