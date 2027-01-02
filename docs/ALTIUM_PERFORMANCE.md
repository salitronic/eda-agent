# Altium read checks and timing

Run `eda-agent health` to see which interpreter, package, workspace and
on-disk script are in use. In a running session, `app_ping` can confirm
the version Altium has loaded. Reload the script project after updating.
An offline health check cannot confirm which code is in Altium's memory.

## Trusting a read

* For a schematic inventory use `obj_query` or `obj_count` with
  `scope="project:PATH"` and `require_all_sheets=True`. Leave the query
  limit at zero. This checks sheet counts, including unloaded sheets.
  An incomplete or unverifiable read withholds the objects or count.
  Use `proj_load_sheets` explicitly before retrying. Older scripts
  may require an extra project document query. This check does not
  establish sheet identity or freeze the project during edits.

## Partial PCB geometry

`pcb_read_geometry` reads one page from the focused board. Use the full
path of that PCB in every call. The Altium script checks the file before
walking the objects and returns its identity. The Python side checks the
file, protocol, filters and page counts before exposing the page. A
script without scoped reads must be reloaded. No selection, board export
or full-board cache is needed.

These are example MCP arguments. Replace the path and names with your own.

```json
{
  "expect_file": "C:/Example/Demo.PcbDoc",
  "nets": ["BUS A", "BUSA"],
  "routes_only": true,
  "limit": 6000
}
```

* Batch net names. The route reader walks the net table once and visits
  only the requested nets' direct tracks, arcs and vias. It skips footprint
  primitives and polygon members. Omit `routes_only` to search all copper,
  including inherited pour nets. Use `section="pads"` to get terminals
  separately. A component filter on copper selects footprint primitives.
* A zero count means there are no matching objects on that page.
  Check that the net exists before interpreting an empty page as an unrouted net.
  The names in one filter are alternatives. Filters intersect. Empty
  lists, blank names and names with commas are rejected.

```json
{
  "expect_file": "C:/Example/Demo.PcbDoc",
  "bounds": [100, 200, 150, 260],
  "length_units": "mil",
  "margin": 5,
  "nets": ["BUS A"],
  "include_neighbors": true,
  "bounds_only": true
}
```

* Bounds are absolute, ordered left, bottom, right, top. The margin
  expands all four sides. The window includes touching bounding boxes.
  Tracks with both endpoints outside can match. Extents can include masks
  and empty space inside an outline. An unavailable extent on a candidate
  stays in the page with `bounds=null` and increments `unknown_bounds`.
  This search does not clip geometry or compute exact shape intersections.
* The spatial iterator accelerates windows where available. Vias, polygon
  outlines and components use their own passes to protect edge matches
  and grouped objects. Use `bounds_only` for a first look. It skips shape,
  stack and body detail on the Altium side. To inspect one layer, omit
  `include_neighbors` and supply `kinds="track,arc"` and `layer="TopLayer"`.
  A layer filter can exclude MultiLayer vias.
* `include_neighbors` tags matches with `target` and keeps other objects
  from the same section across all layers, including other nets. Read
  copper, pads and components separately as needed. Returned coordinates
  including `window_coord` are raw Altium integers. Divide by the reply's
  `coord_per_mil` or `coord_per_mm`. Angles are in degrees.
* `partial` is always true, even on the last page. While `more` is true,
  send `next_offset` as `offset` with the same filters. Paging reopens
  the iterators. Keep the board and selection unchanged. Do not use a
  filtered page as a routing model, a complete netlist or a DRC result.

## Checking an edit on one PCB

1. Focus the board. Call `pcb_run_drc` with its absolute `expect_file`
   and `detail="summary"`. Keep the returned `report_path`. The batch
   checker writes a separate HTML file for each run. A path collision
   stops the check and preserves the earlier report.
2. Use `pcb_check_window` on a small window before and after the edit.
   Give `expect_file`, `bounds`, `clearance` and `min_width` in the same
   session units as the geometry query. Optional `nets` limits targets.
   Neighbors on other nets still participate. Compare the same bounds
   and thresholds, and check `unsupported`, `unseen_nets` and `truncated`.
   The screen tests copper contacts and gaps. Width and possible loose
   end checks cover free straight tracks. Always use Altium for rules
   with different scopes and for whole-net connectivity.
3. Use `pcb_read_geometry` for full track rows. Pass only the desired
   rows as `changes` to `pcb_batch_track_widths`, adding `new_width`
   in session units to each. Keep `v` in raw coordinates. Preview first.
   With `apply=true` the tool checks every row again, asks Altium for
   a backup and checks before the first write. It leaves edits unsaved.
   Give exact `repour_names` if needed and check `repour_pending`.
   The tool verifies widths after the edit and any requested repour.
   Width batches need an absolute board path. They and
   `pcb_apply_geometry_map` share a per-board lock in the workspace.
4. Run another full batch check. Give the two HTML paths to
   `pcb_compare_drc_reports` as `before` and `after`. The comparison
   uses all parsed rows, including duplicates. Only the returned details
   are paged by `offset` and `limit`. Check `complete`, `same_rules`
   and `warnings` first. A possible re-pairing still counts in both
   change lists. It is a hint to inspect the two endpoints.

Keep the board still during reads and edits. The lock only coordinates
these tools. A runtime error after writing starts can leave a partial
edit. Inspect the counters, the open document and the backup before
retrying. There is no automatic rollback. Files in `geometry_jobs`
can contain a complete design. Keep the workspace and reports private.
The newest 20 of these folders and of the DRC reports are kept, and older
ones for at least a week. Copy a backup elsewhere to keep it longer.

## Timing without opening Altium

```text
eda-agent perf
eda-agent perf --log activity.log --prefix job- --json
eda-agent perf --log logs/server-1234.log
```

The default input is the configured workspace's current `activity.log`.
Use an explicit path for archived runs. The prefix matches request IDs,
which may be absent from older or truncated replies. A prefix excludes
Python board-read records because those span multiple requests. Reports
contain aggregates, without the original paths, request IDs or responses.

* Compare equal tasks with the same board revision, parameters, script
  version and cache state. Totals include errors. P95 uses nearest rank,
  so it will be the maximum for small samples. The response length counts
  Delphi string units. Errors include a failed envelope even with an OK
  tag. An incomplete error code is reported as unknown.
* In the new activity log the reply prefix is followed by a tab and
  `phase_ms=setup/handler/write`. Setup covers target and session handling,
  handler includes the work inside the command, and write measures the
  response file. The remainder includes checks, response processing and
  cleanup. Timer resolution can leave short phases at zero. Older rows
  still contribute to totals. Each phase has its own sample count.
  Solver and apply times are nested in the handler. Avoid adding them
  again. Layout section totals are subsets of the command totals.
* For Python `read_live_board` calls, open the relevant workspace
  `logs/server-<pid>.log` with the same command. Successful reads are
  grouped by text import, script fallback or cache hit (kept). Timings
  separate initial stamp, bridge calls for data, verification stamp and
  local processing. Object counts sum the returned pads, tracks and vias
  across reads. These timings overlap the Altium activity log. No timing
  data is written to the board or cached model.
