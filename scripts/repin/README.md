# Repin an explicit bank of interchangeable outputs

Offline example using the existing Altium MCP tools. No server changes, separate server, file parser or router. Run `python -m unittest -q` here for synthetic tests.

`altium_repin.py bank-plan input.json` consumes an active-session capture, computes a minimum-cost assignment using exposed copper ends, checks alternatives and returns exact edit selectors. Redirection to a file keeps large results out of model context. `plan` and `propose` support manually locked pairs and relocations. `prepare PLAN BEFORE` and `verify PLAN AFTER` validate per-object readback. The latter also checks compiled pins if the capture includes `schematic`.

## Optional client adapter

Import `repin` from `repin.mjs` from a client with an existing Altium connection. Supply `call(name,args)` returning the unwrapped tool result (throw on errors, use mils), and `solve(manifest)` running the Python bank-plan command on a fresh temporary JSON capture and returning its parsed output. Do not start a second server. Example of a synthetic profile:

```js
const profile = {
  board: "C:/demo/example.PcbDoc", project: "C:/demo/example.PrjPcb",
  sheet: "C:/demo/control.SchDoc", backup: "C:/demo/new-backup.PcbDoc",
  pins: {"U1.1":[1100,1000], "U1.2":[1100,900]},
  receivers: ["U2"], allowSpare: false
}
const summary = await repin(profile, call, solve)
```

The board must be active and the matching sheet open and saved. Label anchors are absolute sheet coordinates in mils. List only outputs deliberately declared interchangeable by the designer. Use a separate profile for each electrical and logical equivalence class. GPIO mux modes, boot states, timing, bus ordering and firmware mappings are not inferred. Do not use for fixed-function address bits or control lines. Only direct point-to-point nets with unique receiver pads are eligible. Multiple loads, completed connections and excluded devices stay fixed. Up to one spare with an existing wire end and no conflicting directive is supported. Exclude all power, clock, shared or reserved signals from the profile.

Before applying, back up the sheet and check the proposed changes. Passing a literal true as the fourth argument permits edits. This writes and saves the control sheet, validates compiled pins and changes net assignments on the active PCB, leaving it unsaved. No geometry is routed. The process is not atomic across documents. Stop on mismatch and inspect both documents before retrying. Do not edit concurrently. Keep the backup path unique. No automatic changes to firmware, rules or bus definitions.

The script scores straight-line gaps between open endpoints, not routable length or signal integrity. It declines ambiguous choices, missing identities, unsupported copper and long changed gaps. Review DRC and synchronization separately. The terminal model assumes ordinary tracks and through vias. The via normalization checks centre, layer, net and symmetric expansion up to 2 mil.

A manifest contains board (absolute path), length_units (mil), drivers (output pad IDs), spare (optional list), targets (net to receiver pad), pads and copper (obj_query rows), and connected (pad ID to pcb_connected_copper result with objects). See the tests for a minimal complete example. A readback capture contains active (app_get_active_document), readback (obj_query using the plan's readback arguments), and optionally schematic (proj_get_connectivity_many). No proprietary project data is needed.
