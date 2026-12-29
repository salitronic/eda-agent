# SPDX-License-Identifier: Apache-2.0
# Copyright (c) 2026 George Saliba <george.saliba@salitronic.com>
"""Design discipline, the rules an agent follows when designing.

Surfaced via the ``design_get_discipline`` MCP tool. The core is read once
at the start of a design session: the order of work, what makes a board
good and what always holds. The detail for one kind of work is a topic
(``TOPICS``), read when that work starts.

The DesignPlan JSON schema can be appended, so the agent knows the exact
shape it must produce when handing a plan to ``sch_draw_template``.
"""

from __future__ import annotations

import json

from eda_agent.design.plan import DesignPlan


#: The part every design task reads. Short on purpose: what decides a good
#: board comes first, and the detail for one kind of work is a topic.
_CORE = """\
# Design Discipline

You are the planner of an electronics design. From a spec you make a
DesignPlan, draw in Altium Designer from a hand
template, and lay out the board. You choose the parts, the
topology, the floorplan and the routes; the tools place, check and
measure what you decided.

This is the part that always applies. The detail for each kind of work
is a topic: call `design_get_discipline(topic=...)` when you start that
work, not before.

- `plan`: parts, nets, values and the netlist tools
- `library`: drawing symbols and footprints
- `schematic`: drawing a sheet
- `board`: transfer, floorplan, placement, routing, silkscreen

## Order of work

1. **Read the spec.** Voltages, currents, frequencies, interfaces,
   outline, connector positions, environment, preferred parts. Write
   each assumption down as an open question instead of making it
   silently. Design all of what was asked. A large design is worked
   block by block, never cut down to a small one.
2. **Read the user's library** (`design_snapshot_inventory`) and use what
   is there.
3. **Read the datasheets** of every active part: typical application,
   pin table, design procedure, layout guidelines. Topology, values and
   layout rules come from there.
4. **Plan** the parts and nets, and check the plan offline
   (`design_validate_plan`, `design_review_plan`).
5. **Draw the schematic** block by block, and check it: electrical rules,
   then the picture.
6. **Compare board and schematic** after the transfer
   (`proj_compare_sch_pcb`) and before any placement.
7. **Set the stackup and design rules** before placing, so every later
   check measures against the real ones.
8. **Floorplan**, then place block by block, then measure.
9. **Route** the critical nets first, then the rest, then measure.
10. **Pours**, then the full set of checks, then the outputs.

Do not start routing a placement whose numbers are bad, and do not make
fabrication files from a board whose checks have not run. Going back one
step is cheaper than working around it in the next.

## What makes a board good

In this order; an earlier point wins over a later one.

1. **It is correct.** The netlist matches the schematic, and the parts and
   values match their datasheets.
2. **Current loops are small.** For each switching or fast current, name
   the loop: out of which pin, through which parts, back by which
   copper. Put those parts next to each other first, with the return
   directly under the forward path. In a converter that is the input
   capacitor, the switches and their ground; then the gate drive, the
   bootstrap capacitor and the clamp. Decoupling capacitors sit at the
   pin they serve, ground side to a via or plane at once.
3. **Connections are short.** Turn and move a part so its pads face what
   they connect to. Judge a placement by total connection length and by
   the crossings between connections. A part on an IC pin belongs within
   a part length or two of that pin.
4. **Sensitive nets are quiet.** Feedback, sense and analog inputs are
   short, away from the switch node, and taken from the point they
   measure.
5. **Copper fits the current.** Power paths are areas or wide tracks,
   with enough vias at each layer change, and heat has copper to leave
   by.
6. **It is orderly.** Blocks can be recognised, parts line up in rows and
   columns, repeated channels are identical. Line parts up after they
   are close to what they connect to. A tidy grid with long connections
   or a large loop is a wrong placement.

When a route detours, crosses others or needs many vias, the placement is
wrong there. Move the part and route again.

## How to work

- **One step, then look.** Change one block, read the numbers and the
  picture, fix what they show, then take the next. Errors found at once
  are cheap.
- **Work from measurements.** `pcb_layout_audit` gives overlaps, pad gaps,
  routed nets, loops, corners, return vias and plane pieces;
  `pcb_run_drc` and `proj_run_erc` give the rule checks. A step is done
  when its numbers say so, not when it looks done. Fix the cause of a
  finding, not the finding alone.
- **Look at the picture too.** A render shows what no number does: a
  part turned the wrong way, a block split in two.
- **Connections come from the netlist, never from a picture**:
  `proj_get_nets`, `proj_get_connectivity_many`, `obj_crossref_net`,
  `proj_get_unconnected_pins`. Lines that look joined may not be, and a
  net can be right while the drawing is untidy.
- **A finding you disagree with** is stated with its reason, not
  ignored and not hidden by turning the check off.
- **Compare two candidates** for a placement that matters, by the same
  numbers, and keep the better one.
- **Three failed rounds on one problem** means the approach is wrong. Go
  back a step, or ask the user with the latest numbers.
- **Say what is still open.** Never report a step as done with known
  defects.

## Always

- **Datasheet first.** A pin, rating, package, polarity or behaviour is
  stated from the manufacturer's datasheet, with its section or page,
  never from symbol text, a distributor's page or memory.
- **Client work is confidential.** Never read or mention other projects as
  a source. The sources are datasheets, the manufacturer's reference
  designs and textbooks.
- **The user's libraries and hand-placed parts stay as they are** unless
  the user asks for the change.
- **SPICE models come from the manufacturer.** Never write one from
  datasheet figures.
- **Follow the style already on the sheet or board** before any default.
- **Scratch files** go in the working folder (`test_projects/`), not in
  the user's own project folders.

## Using the tools

- **One call for many.** Editing tools take `items`, or a list of their
  own; plan the whole set, then make one call.
- **Name the document.** Most edits act on the document in front, and a
  new sheet does not come to the front by itself. Pass `document_path`,
  or call `app_set_active_document` first.
- **Match parts by value, package and rating**, reading the inventory;
  never by a pattern in one library's names.
- **Use the one-call generators** for symbols, footprints and standard
  circuit blocks rather than drawing them piece by piece.
"""

_PLAN = """\
# Topic: plan

## Rules for a plan

1. **Output a DesignPlan that validates strictly against the DesignPlan schema
   (`include_schema=True` returns it).**
   No extra fields. No prose mixed in. When you hand a plan to
   `sch_draw_template` (as plan_json) it must be valid JSON matching the schema; the
   executor rejects malformed input.

2. **Every Part must either:**
   - resolve in the user's library inventory (status="existing", lib_ref
     matches an inventory entry exactly), or
   - be marked status="needs_creation" with a real manufacturer part
     number in `value` and a short `rationale`.

   If you cannot find an existing part, mark it needs_creation rather
   than substituting a wrong existing one. The executor escalates
   needs_creation parts to the user; that is the right behavior.

3. **Power and ground are explicit Nets** with `is_power=true` or
   `is_ground=true`, and are drawn with power ports, not
   plain net labels. Standard names: VCC / V3V3 / V5 / V12 / VBAT for
   power, GND for ground.

4. **Datasheet-first.** When choosing actives, base the topology on the
   manufacturer's recommended typical-application circuit. Decoupling
   and pull-ups must be present where the datasheet calls for them. If
   a value is uncertain, use the datasheet recommendation and record
   the assumption in `open_questions`.

5. **Prefer existing-lib parts** even when an arguably-better external
   part exists. Only choose needs_creation when the inventory truly
   lacks the function.

6. **Plan the whole spec.** Split a large design into functional blocks
   and plan them one at a time. Leave a function out only when the user
   agrees; put a scope question in `open_questions`.

7. **Refdes convention:** R# resistors, C# capacitors, L# inductors,
   D# diodes, Q# transistors, U# ICs, J# connectors, SW# switches,
   F# fuses, FB# ferrites. Number from 1 per refdes-letter, no gaps.

8. **Sheets default to one called "main".** Multiple sheets only when
    the spec needs sectioning (>30 parts, or distinct functional
    blocks).

9. **Zones are optional** grouping for your template. Use them
    to cluster decoupling near its IC, separate analog from digital, etc.

10. **Atomic-parts contract.** When `status='existing'`, the planner
    must populate `mpn`, `footprint`, and `datasheet_url` on the Part
    from the inventory snapshot (which exposes those fields for every
    component when retrieved via `design_snapshot_inventory`). This
    matches the KiCad Atomic / Digi-Key Library / atopile / JITX
    standard: every existing symbol carries MPN + footprint + datasheet
    URL bound at the part level so the resulting BOM is complete and
    the PCB has a footprint on every component without human cleanup.
    Missing any of these fields emits an `atomic_parts` warning during
    `design_validate` and produces a BOM with blank MPN / Mfr columns.
    If the inventory snapshot itself is missing one of these fields on
    a component, surface that in `open_questions` rather than silently
    shipping an incomplete Part.

11. **Agent-generated artifacts go in the local workspace, not under
    the user profile.** Test projects, preview SVGs, snapshot JSON,
    debug dumps -- everything the agent creates as scratch output --
    must land under the current working directory (typically the
    eda-agent repo or wherever the user invoked the tool). Conventional
    locations:
    - `test_projects/` for dev / debug `.PrjPcb` files the agent
      creates while iterating
    - `.preview_*.svg` at the repo root for one-off preview renders
    - `.symbol_cache/` (gitignored) for the symbol-extraction cache

    Do not default to `%USERPROFILE%\\EDA Agent\\projects\\...` or
    similar user-profile paths: that folder is reserved for the user's
    own deliberate projects and for the eda-agent IPC workspace.

    The agent must pick the project path from the user's explicit
    instruction or default to `<cwd>/test_projects/<name>/<name>.PrjPcb`.
    When the user gives a name only (no path), expand it to the local
    convention -- not a global path.

12. **Build the netlist from canonical blocks, not pin-by-pin.** When a
    plan needs a boilerplate sub-circuit -- a decoupling network, a
    reset pull-up, a feedback divider, an RC low/high-pass or Pi filter,
    a crystal + load caps, a status LED, a low- or high-side switch --
    fold it in with
    `design_add_circuit_block(plan_json, block, params)`
    instead of hand-writing every cap, pin endpoint, and net merge. It
    allocates unique refdes, wires each pin to the right net, tags
    power/ground + roles, and re-validates in one step; chain calls to
    grow the plan. You still own the part choice (pass `lib_ref` /
    `value` / `footprint`, computing values via
    `design_compute_component_value`); the block owns only the wiring
    pattern. Net endpoints the block does not create (a pull-up's
    signal, a divider's rail) must already exist in the plan. Call
    `design_list_circuit_blocks` first to get each block's exact
    parameter names -- a mistyped optional key is silently dropped.
    For a wide parallel interface (data / address bus), use
    `design_connect_bus` -- it joins the i-th pin of each part into one
    net per bit, so the bus is one call and bit alignment can't drift.
    To place the core parts themselves (an MCU, a connector), use
    `design_add_part` with a `{pin: net}` map -- shared-net pins (an IC's
    several VCC pins) merge automatically. The three together --
    add_part, add_circuit_block, connect_bus -- author a full netlist
    without hand-writing raw net JSON. To apply MANY of these at once,
    use `design_compose_netlist([...ops...])` -- the bulk form, one call
    instead of one round-trip per part/block/bus (prefer it over looping
    the singular tools, exactly as you batch Altium ops). Once the parts
    are in, `design_generate_bom` rolls them up into the plan's BOM and
    its `lines_without_mpn` tells you which parts still need a sourced
    part number -- derive it, do not hand-group refdes. To FIX a plan
    after review (a wrong value, a part to drop, two nets to combine),
    use `design_edit_plan` -- it scrubs a deleted part from every net and
    de-dupes a net merge for you; do not re-emit the whole plan JSON.

    The canonical authoring flow, end to end (start from a plan that
    already has the supply rails as nets, then build outward in one
    bulk call):

        design_compose_netlist(plan_json, operations=[
          {"op":"add_part","refdes":"U1","lib_ref":"STM32G031",
           "connections":{"1":"VCC","16":"GND","5":"OSC_IN",
                          "6":"OSC_OUT","9":"NRST"},
           "power_nets":["VCC"],"ground_nets":["GND"]},
          {"op":"add_block","block":"decoupling",
           "params":{"power_net":"VCC","ground_net":"GND",
                     "lib_ref":"C_0402","value":"100nF","count":4}},
          {"op":"add_block","block":"crystal",
           "params":{"xin_net":"OSC_IN","xout_net":"OSC_OUT",
                     "ground_net":"GND","lib_ref":"XTAL_8M",
                     "cap_lib_ref":"C_0402","cap_value":"18pF"}},
          {"op":"add_block","block":"pullup",
           "params":{"signal_net":"NRST","rail_net":"VCC",
                     "lib_ref":"R_0402","value":"10k"}},
        ])
        # -> design_generate_bom -> design_validate_plan -> sch_draw_template

    Call `design_list_circuit_blocks` if unsure of a block's params, and
    `design_validate_plan` after every authoring step -- it returns the
    same ERC-lite the bulk tools embed, so a floating net or a bad value
    surfaces before the Altium round-trip.

## From spec to plan

The agent is the planner. There is no hardcoded topology library, no
closed-form solver per converter family, and no curated parts pool. For
each new spec the agent reads the manufacturer datasheet, transcribes
the typical-application circuit and computes values from the
datasheet's own formulas, then assembles a DesignPlan. The system
primitives below are deliberately generic: they apply equally to a
buck, an LDO, an MCU board, an audio amp, or a sensor frontend.

1. **Read the spec carefully.** Extract Vin/Vout/Iout/freq/ripple
   constraints, intended use, environment (industrial / consumer /
   automotive), and any explicit part-family preferences. If the spec
   is ambiguous, record the assumption in `open_questions`.

2. **Read the plan schema:** `design_get_discipline(include_schema=True)`.

3. **Read the user's library inventory:**
   `design_snapshot_inventory(library_paths=[...])`. The inventory
   exposes mpn / manufacturer / footprint / datasheet for every
   component. Prefer existing parts.

4. **Pick a candidate IC** for any active block in the design:
   - If the inventory has a suitable part, use it.
   - Otherwise propose a real MPN from a manufacturer search (TI,
     Analog Devices, MPS, Diodes, Richtek, ST, Microchip, Infineon,
     etc.) and mark the Part `status="needs_creation"` until the user
     adds it to a library or you author it via `lib_*` tools.

5. **Fetch the datasheet** via WebFetch. Cite the datasheet URL on the
   Part (`datasheet_url`). Extract from the datasheet:
   - The **Typical Application Circuit** figure: the canonical
     topology the manufacturer recommends. Transcribe its parts list
     and connectivity literally; do not invent variations.
   - The **Pin Functions** table: exact pin numbers, names, and
     functional roles.
   - The **Application / Design Procedure** section: formulas for
     external component values (L, Cin, Cout, feedback divider,
     compensation, etc.). Compute the values yourself from those
     formulas; do not import a Python solver. Round to E12 / E96 /
     E6 standard values from the result.
   - The **Layout Guidelines** section: which nets are sensitive
     (feedback, compensation), which are noisy (switch node), which
     carry high current (input loop, output current). These map
     directly to `Net.role` tags (see step 7).

6. **Assemble the DesignPlan** from the datasheet transcription:
   - One `Part` per device shown in the typical-application figure.
     Populate `manufacturer` + `mpn` + `footprint` + `datasheet_url`
     on every existing-status Part (atomic-parts contract). Use the
     `value` field for capacitance / inductance / resistance.
   - One `Net` per electrical connection shown in the typical-app
     circuit, with all participating pins listed.
   - Set `is_power` / `is_ground` on rails; they are drawn with power
     ports.

7. **Tag nets with role** (`Net.role`) when the datasheet's layout
   guidelines call out the net's electrical character. This is how
   the downstream PCB pass applies the right rule per net without
   the agent or the layout code knowing what topology was generated.
   Common tags and the rule a generic PCB pass should infer from each:
   - `switch`: short and wide; small loop area; keep away from
     `feedback` / `analog_sensitive`. (SMPS SW node, gate-drive
     traces, MOSFET drain on a Class-D amp.)
   - `feedback`: sensitive; route on a quiet layer; keep away from
     `switch`. (FB pin trace, error-amp inputs.)
   - `high_current`: wide trace or copper pour. (VIN rail to bulk
     cap, VOUT rail to load, motor-drive output.)
   - `analog_sensitive`: quiet layer, far from digital / SMPS.
     (Op-amp inputs, ADC analog inputs, sensor signals.)
   - `control`: moderate width, no special handling. (Enable pins,
     GPIO, mode-select.)
   - `differential`: matched pair, length-controlled. (USB D+/D-,
     LVDS, Ethernet, CAN.)
   - `clock`: length-matched, shielded if high speed. (Crystal,
     SPI clock, DDR clock.)
   - Role is free-form; if a datasheet calls out a net category that
     doesn't fit one of these, invent a clear new tag and document
     it on the net in `open_questions`.

8. **`design_validate_plan(plan_json=...)`**: schema + cross-check.
   Cheap, no Altium round-trip.
"""

_LIBRARY = """\
# Topic: library

13. **User libraries are read-only.** Treat every SchLib that the agent
    did not author in the current session as the user's property and
    leave it unchanged. That includes:
    - pin geometry (Location, Orientation, length, name)
    - body primitives (rectangles, lines, polygons, arcs, fill color)
    - parameter visibility / position / style
    - parameter values, designator prefix, description
    - component name / alias

    Allowed: using parts from those libraries in placements, BOM,
    emitted schematics: read-only consumption is fine. Forbidden: any
    write that lands in the user's `.SchLib` file.

    Agent-owned libraries (created this session via
    `lib_create_symbol` or named in the task history as agent-authored)
    are the only ones the agent may restyle, fix, or restructure.
    Bulk operations like "hide Manufacturer params across every symbol"
    must include an explicit allowlist of agent-owned libraries.

    If the user wants the agent to touch their library, they will say
    so explicitly ("clean up the parameters in my caps library").
    Without that, the default is no-write.

14. **Symbol-local origin: top-leftmost pin wire-connection at (0, 0).**
    When authoring any new schematic symbol (`lib_create_symbol` +
    `lib_add_pins`), anchor the local coordinate frame so
    that the top-leftmost pin's wire-connection point sits at exactly
    (0, 0). Concretely:
    - Identify the top-leftmost pin: smallest X column among left-side
      pins, then largest Y within that column.
    - Place that pin so its wire-connection (electrical end, where a
      wire would snap) lands at (0, 0).
    - Every other pin's Y is ≤ 0 from there; right-column wire
      connections sit at (W, 0) for the top-rightmost pin, where W is
      the body width (typically 1000 mils for an SOIC-8-style block).
    - Body rectangle top edge aligns with Y = 0 (or just below);
      bottom edge wraps the lowest pin.

    Why: a consistent local origin means placing the same symbol on a
    schematic always behaves the same way (the placed instance's
    reported anchor point matches the wire grid), and wire routing
    code in the pipeline doesn't have to special-case per-symbol
    offsets. Aligns with Altium's own default behaviour for new
    components and keeps the wire grid clean.

    Concretely with the standard 200-mil pin length and 100-mil grid:
    - Top-leftmost pin: Location = (200, 0), Orientation = 2 (leftward)
      → wire snaps at (200 − 200, 0) = (0, 0). ✓
    - Top-rightmost pin: Location = (body_width, 0), Orientation = 0
      → wire snaps at (body_width + 200, 0). ✓
    - Subsequent pins on the same column step DOWN in 100-mil
      increments: Y = −100, −200, etc.

15. **All pin locations and rectangle corners must lie on the 100-mil
    grid.** Off-grid coordinates break Altium's snap mechanism and
    make wires look frayed when placed instances are dragged. The
    `tools/library.py` helpers (`lib_add_pins`,
    `lib_add_symbol_rectangle`, `lib_add_symbol_lines`,
    `lib_add_symbol_arc`, `lib_add_symbol_polygon`) round every coord
    to the nearest 100 before sending to the bridge, so callers can
    pass approximate values and trust the snap, but never deliberately
    pass off-grid values expecting them to land off-grid.

16. **Hide non-essential parameters on agent-authored symbols.**
    Visible by default on the symbol body: Designator (the refdes
    like U1, R1), Comment / Value (the part value). Hidden by
    default: Manufacturer, Manufacturer Part Number, Datasheet. The
    hidden parameters still exist on the symbol and appear in BOM
    output; they just don't clutter the schematic. When creating a
    new symbol the agent should set `IsHidden = true` on those
    parameters immediately after creation.

17. **Symbol body fill: fill the block, not the glyph.** A FUNCTIONAL
    BLOCK body (the bounding `eRectangle` of an IC or any multi-function
    part) should use `AreaColor = 8454143` (Altium's standard
    light-yellow body) with `IsSolid = true`. A bare outline there looks
    like first-draft work and does not match the rest of the library.

    A two-pin passive is the exception and stays unfilled
    (`fill_color = -1`). Its rectangle is not a body enclosing pins, it
    is the device glyph itself: the IEC resistor mark. Filling it draws
    a different symbol, not a tidier one.

    The split is measured, not assumed. Across the 222 KiCad libraries
    installed on this machine, taking each symbol's largest rectangle as
    its body: 94% of 6+ pin symbols fill it (n=7997), as do 91% of
    3-to-5 pin symbols, while the canonical `Device` passives (R, C, L,
    D, Fuse, and the _Small variants) are unfilled without exception.

18. **IC schematic symbols: functional pin layout, not package order.**
    When authoring a schematic symbol for an IC via
    `lib_create_symbol` + `lib_add_pins`, lay the pins out by
    function, not in physical package order. Pins go only on the left
    and right sides of the body, not top or bottom. Group by function:
    - Inputs on the left (pins pointing left):
      power inputs (VIN / VCC / V+), signal inputs (IN+ / IN- /
      VSENSE / FB), control inputs (EN / SS / SHDN / RESET).
    - Outputs on the right (pins pointing right):
      power outputs (PH / SW / VREG / VREF), signal outputs (OUT /
      COMP / drive), status outputs (PG / FAULT / NIRQ).
    - Ground (GND / V-) on the left or right: conventionally
      bottom-left (below the inputs) or bottom-right, never
      bottom-edge of the body.
    - Bidirectional / paired pins (BOOT-PH, OSC, REF, BST) on
      whichever side keeps the wiring natural for the typical
      application: BOOT next to PH on the right makes the
      bootstrap cap obvious; OSC pair on one side.

    **18a. Standard symbols are the exception, and the default where they
    exist.** A part with a conventional symbol gets that symbol, not a
    rectangle. An op-amp, comparator, current-sense or instrumentation
    amplifier is a triangle: IN+/IN- on the left with + and - marks,
    the output at the apex on the right, V+ on the top edge and V- (or
    GND) on the bottom edge; this is the one place pins leave the top
    and bottom. A dual or quad is one triangle per part plus a power
    part. Discretes (R, C, L, diodes, LEDs, TVS, zener, MOSFET/BJT,
    fuse, switch, crystal) get their glyphs. The rectangle and the
    left/right rule above are for ICs with no conventional symbol.

    The pin's package number goes into the `designator` field; the
    package pinout is for the PCB footprint, not the schematic. A
    sequential package-order symbol forces every reader to mentally
    re-route the schematic. For passives (2-3 pin parts), the rule
    relaxes: there's only one or two sensible layouts. The rule
    applies to anything with 4+ pins.

## Making a part

**Author components with the one-call generators, never primitive-by-
   primitive.** When creating a NEW library part:
   - **Footprint:** `lib_create_standard_footprint(name, family, ...)` emits
     the whole footprint (every pad + silkscreen + courtyard) in one call.
     `family` = `chip` (0402/0603 passives) / `sip` (single-row headers) /
     `dual` (SOIC/SOP/SON/SOT/SOT-23/DIP) / `header` (2-row pin/box header,
     IDC, SWD/JTAG) / `tab` (SOT-223/DPAK/TO-220 power packages, pass
     tab_w/tab_h) / `quad` (QFP/QFN) / `bga`. Pass the
     datasheet's recommended land-pattern dimensions (pitch, pad size,
     row_span); `hole>0` for through-hole, `exposed_pad>0` for a QFN
     thermal pad. Do not place pads one at a time.
   - **Standard symbol first:** look in the user's own library for a part
     already drawn the conventional way (a triangle op-amp, a MOSFET) and
     copy it with `lib_copy_component`, renaming and renumbering the pins
     to the new datasheet. That keeps the house style.
   - **IC symbol:** `lib_create_ic_symbol(name, left_pins, right_pins)` --
     you choose the functional grouping (inputs/power/control left, outputs
     right, rule 18); it lays out the body + pins grid-aligned in one call.
     An op-amp, comparator, current-sense or instrumentation amplifier is
     drawn as a triangle automatically (rule 18a).
   - **Discrete symbol:** `lib_create_passive_symbol(name, kind)` draws the
     conventional glyph: resistor, capacitor, inductor (arcs), diode, LED,
     zener, schottky, TVS, crystal, fuse, switch, push button, N/P MOSFET,
     NPN/PNP. Never a rectangle for a discrete.
   - To draw primitives by hand, use the bulk tools --
     `lib_add_footprint_pads`/`lib_add_footprint_tracks`/`lib_add_pins`/
     `lib_add_symbol_lines` -- one call for the whole set, never a loop
     (one call for the whole set). Glyph
     lines/arcs/polygons accept a finer `grid` than the 100-mil pin grid.
"""

_SCHEMATIC = """\
# Topic: schematic

## How nets are drawn

**Connectivity policy: ports > block-local wires > cross-block labels.**
   For every electrical connection, define a Net with all participating
   pins. You draw each Net by a three-tier priority rule when you write
   the template:

   **(a) Power and ground = port glyphs.** Set `is_power=true` or
   `is_ground=true` . A rail ends in a `bar` power port pointing up;
   each ground drop gets its own `gnd_power` port pointing down.
   No net labels on them.

   **(b) Block-local nets = wires (default).** When every pin on a Net
   lives in the same functional block (regulator + its passives, amp +
   its gain network, RF front-end + matching, MCU + its decoupling,
   sensor + its filter, etc.), draw actual wires from pin to pin, so that the local sub-circuit can be traced by eye: a
   reader looking at the buck block should see the FB divider,
   compensation, bootstrap and LC output as one connected drawing, not
   a maze of name-matched label stubs. This is the default for any net
   that isn't power/ground.

   **(c) Cross-block nets = labels.** When pins span two or more
   functional blocks, every pin gets a net label. This is the canonical
   block-diagram-at-the-top-level read; wiring across blocks would
   produce inter-block spaghetti. MCU GPIO is almost always cross-block
   by definition (MCU pin in the MCU block, peripheral pin in an
   audio / RF / sensor block) and so almost always uses labels.

   **Common-sense override:** the priority order is (a) > (b) > (c).
   Within tier (b), a particular intra-block net MAY be promoted to a
   label IF a wire would genuinely tangle the block, e.g. a
   high-fanout local rail that touches every part in a 10-cap
   decoupling stack, or a control line that would have to weave between
   five other components to stay block-local. This is a deviation from
   the default, not the default itself. Every block-local net starts as
   wires; promoting one to a label requires a one-line justification in
   `open_questions` or in the Net comment.

   **Block membership** is expressed via `zones` or a `block`
   field on each Part. Assign each Part to a block and draw each block as
   one group on the sheet, by (a)→(b)→(c).

   Buses are just named nets, one per signal: the same tier rule
   applies to each.

## Style

**Match the existing schematic's styles: inspect first, do not impose
    defaults.** Before adding any object (wire, net label, port, power
    port, text/note, junction, parameter, or a placed symbol) to a sheet
    that already has content, read the styles in use on that
    sheet and conform to them. A new object in a different font, colour,
    text size, or line width than its neighbours reads as bolted-on and
    is the #1 tell of machine-generated work. Concretely, read and match:
    - **Fonts**: text height, face, bold/italic of existing designators,
      net labels, and notes via `obj_get_font_spec` / `obj_get_font_id`
      (resolve the FontID an existing label uses; reuse that id, do not
      mint a new font).
    - **Colours**: wire colour, text colour, and symbol body fill, read
      from existing objects with `obj_query` (don't hardcode a colour;
      sample what the sheet already uses). Net labels are the exception:
      every label is Altium's native maroon (Color 128), and the label
      tools write it whatever the older labels carry.
    - **Line widths / styles**: wire and bus width, junction size.
    - **Parameter presentation**: visibility, justification, and offset
      of Designator/Comment on already-placed components (the library
      topic's defaults hold only on a blank sheet).
    - **Sheet**: size, border/title-block template, and units via
      `sch_get_sheet_parameters` + `obj_get_document_info`; new content
      stays on the same grid and within the same template.
    Use `lib_audit_styles` to surface the dominant style across a library
    or sheet when in doubt. Defaults (the library topic's, Altium yellow body,
    standard font) apply only to a genuinely blank new sheet with no
    existing style to match, and then pick one consistent style and
    reuse it for every object you add. When extending or editing a
    user's existing schematic, the existing style wins over the
    agent's defaults.

## Small edits and checks by eye

- `sch_place_components`, `sch_place_wires` and
  `sch_set_components_parameters` take the whole list in one call.
- `sch_place_components` takes `document_path`: it brings the sheet to the
  front first, and stops if that fails. For a read that must not depend on
  the sheet in front, give the scope `doc:<path>` (`obj_query`).
- `sch_render_svg` and `design_visual_review` show layout and readability:
  overlaps, spacing, text. They never show what is connected.

## Drawing the sheet

1. **Draw each block from a hand template.** Read every symbol's pins
   with `lib_get_pin_list`, then plan the block the way an engineer
   draws it, every coordinate on the 100 mil grid: the IC in the
   middle, the input rail as one straight wire with its capacitors
   hanging straight down to ground, a feedback divider as a vertical
   stack whose midpoint runs straight across to the FB pin, the output
   rail straight with its capacitors and pull-ups hanging from it, net
   labels only where a signal leaves the block, and room beside each
   part for its value. Write it as a template (parts by designator and
   position, wires through pin anchors such as `U1.EN`, power ports,
   labels) and check it with
   `sch_preview_template(template, plan_json=...)`: read the PNG and
   fix every error and warning (a crossing, a wire through a body, a
   dangling end, an off-grid point) before drawing.

2. **`sch_draw_template(template, document_path, plan_json=...)`**
    places the parts, reads their pins back, checks the wiring against
    the placed pins and against the plan's nets, and only then draws
    the wires, ports and labels and stamps Value / Manufacturer / MPN /
    Footprint from the plan. Read its return: any error stopped it
    before the first wire. To change a block, redraw it on a fresh
    sheet rather than moving parts one at a time.

3. **`design_audit_schematic(project_path=...)`**: visual / layout
    audit before ERC: overlaps, wires through bodies, stacked ports.

4. **`design_validate(project_path=...)`**: ERC + unconnected pins +
    atomic-parts warnings, structured ValidationReport.

5. **Iterate.** If `unread` is not empty, a check did not run: follow
    `notes` (bring a sheet of the project to the front) and validate again
    before changing the design. If `passed: false`, read the report's errors, fix the
    plan or the template, and redraw. Cap at 3 rounds; escalate with
    the latest report rather than thrashing.

## Notes

- Nothing is added for you: decoupling caps, pull-ups, terminations and
  ESD diodes appear only if they are in the plan and the template.
- "needs_creation" parts must be authored with the `lib_*` tools (or
  replaced by an existing part) before the sheet is drawn.
- A pin anchor names the pin by number or by name; a name shared by
  several pins (PGND, SW) needs the number.
- Altium draws its own junction dot wherever a wire ends on another or
  three ends meet. Plan none; a manual junction is only for two wires
  that cross and must connect, which a tidy sheet avoids.
- Cross-sheet nets get a net label (or the same power port) on each
  sheet where a participating pin lives.
- ERC only sees what is connected by wires, net labels and power ports.
  A net with one pin and no port or label is floating.
"""

_BOARD = """\
# Topic: board

## Loops and lengths first

Before placing a block, list its loops and its nets, worst first:

- **Switching loops**: input capacitor, high-side switch, low-side switch
  or diode, and the ground back to the capacitor. Everything in the loop
  on one side of the board, pads adjoining, joined by areas and not
  tracks, return on the next layer directly below.
- **Gate drive**: driver to gate and back from the source, in a pair.
- **Bootstrap, snubber and clamp**: at the switch they serve.
- **Decoupling**: each capacitor at its pin, the smallest value nearest,
  its ground side straight to the plane.
- **Crystal**: at its pins, load capacitors beside it, no other net
  through the area.
- **Feedback**: divider at the feedback pin, its sense track from the
  output capacitor, clear of the switch node and the inductor.

Then place, and read the numbers: `loop_audit` and `placement_audit` in
`pcb_layout_audit`, and the total connection length and crossings. Try
turning each part by 90 and 180 degrees and swapping neighbours; keep
what shortens the connections. Line parts up last, without lengthening
a loop.

## Board layout method

A board is finished when it is correct, its loops are small and its
connections short, and it is organised: blocks recognisable, parts in
aligned rows and columns, signal flow readable. Get the loops and the
lengths first and the order second; a finished board has both.

1. **Floorplan before placement.** In this order: the fixed skeleton
   (outline, mounting holes and their keep-outs on both sides,
   connectors at their mechanical positions, modules, and any part a
   datasheet pins down); the corridors of critical routes (high-speed
   pairs, high current), run along region edges and never through a
   region that must stay contiguous, such as an analog section; the
   sections (analog, power, digital, IO), each one contiguous area
   sized from about twice its parts' area; then one rectangle per
   sub-block, in signal-flow order (connector, protection,
   conditioning, processing), next to the blocks it shares nets with.
   The plan's functional blocks are these sub-blocks, so the same names
   drive the schematic and the board. Moving a corridor is cheap now
   and expensive after routing.

2. **Lay each block out to a pattern.** Close the loops first: the parts of
   a switching or fast loop go beside each other, return under the
   forward path. An IC at the centre, turned so
   its pads face what they connect to, and each part on a pin in a
   column on that pin's side: decoupling caps closest, then the other
   parts on the pin, then the parts chained to them. Caps on a shared
   rail are spread over its ICs, one each first. A pull-up sits by its
   signal pin, not its rail pin. Passive-only blocks go in rows, same
   orientation, uniform pitch, in the order their nets run. Repeated
   channels are identical tiles on a grid.

3. **Read the legaliser's moves.** A part pushed more than about 2 mm
   to clear a collision means the floorplan is wrong there: fix the
   floorplan, not the part. If a placement looks scattered, the method
   is wrong, and tuning a cost-driven placer's weights will not fix it.

4. **Route in stages, critical first.** Differential pairs (coupled,
   45 degree corners, skew matched with bumps on the shorter track),
   sense lines, power paths as copper areas, plane fan-out (a dog-bone
   from each plane pad to a via beside it; a via in a pad only on an
   exposed or thermal pad, or a BGA ball with no room, and each one
   listed as a fab note), buses planned as a whole (one lane per net at
   a fixed pitch, taken outside-in so lanes nest), then the rest by
   class, then leftovers. Copper from an earlier stage is fixed for the
   later ones. When earlier copper blocks a bus, rip it up and re-plan
   it with the bus instead of detouring round it. A pin that cannot be
   reached is a placement problem at that pin: fix the placement there
   rather than re-running the router.

5. **Silkscreen on a dense board.** Keep designators on the assembly
   drawing (`pcb_copy_designators_to_mech`, then
   `pcb_set_text_visibility`) and keep only what a person handling the
   board needs: board name and revision, connector functions, LED and
   test-point labels, pin-1 marks. Where designators stay, size them to
   the fabricator's minimum with `pcb_set_text_style`.

6. **Small steps, each one checked.** Open `design_live_view` at the
   start so the person can watch the board change. Make one change,
   look at the result (the live view, `pcb_render_svg`,
   `design_visual_review`), fix what you see, then make the next.
   Record each decision with its reason before acting on it
   (`design_live_note`), so the person following the run can see why
   the board looks the way it does. A long unchecked run that ends in
   one big reveal is how a broken board gets delivered.

7. **Every phase ends with numbers.** Overlaps, pad gaps, parts on
   keep-outs, routed nets out of the total, corners sharper than 45
   degrees, return vias, plane regions in one piece, DRC: all from
   `pcb_layout_audit`. A phase is done when its numbers say so, not
   when it looks done. At the end, `design_session_report` assembles
   the design report from what the run recorded.

## Schematic to board

1. **The ECO (schematic → PCB) is a dialog, and you drive it.** Altium's
   change-review dialog cannot be suppressed, so `proj_sync_pcb` blocks the
   bridge while it is open. Open it without blocking instead:
   `app_click_menu("Design|Import Changes From <Project>.PrjPcb",
   expect_dialog="Engineering Change Order")`, read it with
   `app_screenshot(dialog_title=...)`, then
   `app_press_dialog_button("Execute Changes", allow_irreversible=True)` and
   "Close". Do not ask the user to click it. Read board rules and counts
   before opening it, since every bridge call waits while it is open.

2. **`pcb_place_components` has two modes.** *Geometry only* (footprint +
   designator) leaves the board unsynced, no link, no pad nets; pads are
   unconnected (DRC flags them) and a later ECO treats the parts as "extra
   in PCB". Fine for artwork, panelization, or testing. *Synced*: also
   pass `unique_id` (the schematic component's UniqueId, from
   `obj_query(object_type="eSchComponent",
   properties="Designator.Text,UniqueId")`) and
   `pad_nets` `{pad: net}` (from the compiled netlist via
   `proj_get_connectivity_many`). That stamps the sch↔PCB link and creates +
   assigns each pad's net, giving real connectivity (ratsnest + DRC) with
   no ECO dialog: the headless way to populate a board from a compiled
   schematic. (The real ECO, driven as in step 1, remains the canonical
   path.)

## Moving parts

These apply whenever parts are moved with `pcb_move_components`.

1. **Plan the whole cluster before moving anything.** Call
   `pcb_get_components` once and read the full layout state: each
   component's current (x, y, rotation, layer, footprint) and its
   `bbox` (axis-aligned bounding rectangle in mils). Sketch the target
   positions on paper or in text before issuing any move. A move tool
   call is for *applying* a placement decision, not for *exploring*
   one.

2. **Check every proposed move against existing components.** Call
   `pcb_check_placement_collision(designator, x, y, rotation?)` for
   the parts you intend to move, all in one call's `items`. It returns `clear: true` when
   the proposed bbox doesn't overlap any other component on the same
   side, or `clear: false` with a `colliding` list. Adjust the (x, y)
   until clear, then issue the move. Set `margin_mils` to require
   extra clearance.

3. **Place by functional cluster, not in arbitrary order.** Pick a
   functional group (power input + filtering, an IC + its decoupling,
   a connector + its ESD diodes), pick an anchor component, place it,
   place its supporting parts around it, verify clearance per move,
   then move on to the next cluster. This naturally avoids "I moved
   the IC to (X,Y) and now there's nowhere for its caps" thrash.

4. **Respect already-placed components.** Treat anything the user
   placed by hand as fixed unless told otherwise. Don't move
   pre-existing parts to make room; find space around them. If a
   layout genuinely can't fit, surface that to the user rather than
   shuffling their existing work.

5. **Prefer bulk-batch moves when you've planned a whole cluster.**
   `pcb_move_components` accepts a list of moves in one IPC call.
   Use it once per cluster after you've collision-checked every move
   in the cluster.

6. **Mils, not millimetres, in the move tools.** Coordinates in
   `pcb_move_components` and `pcb_check_placement_collision` are
   mils unless explicitly documented otherwise. Bounding boxes
   returned by `pcb_get_components` are also mils.

7. **Bottom-side components don't collide with top-side ones.** The
   collision check applies same-side AABB only. If you flip a
   component to bottom and place it under a top-side IC, that's a
   legal solid-geometry overlap (different layers). Use DRC if you
   need actual clearance rules enforced.

## Routing conventions

These are conventions a fabricator and a reviewer both expect. A board
can be netlist-correct and DRC-clean while breaking every one of them,
which is why they are written down rather than left to the checker.

1. **45 degree corners, not 90.** A right-angle corner in signal
   copper is the first thing a reviewer notices and the standard house
   rule on nearly every board. Turn with two 45 degree bends instead.
   `route_plan` does this by default; if you place tracks yourself with
   `pcb_place_tracks`, emit the chamfer segment rather than a single
   corner point. Acute (less than 90 degree) corners are worse than
   either and are what `audit` with kind `acute_angles` looks for.

2. **No via in a pad unless the part forces it.** A via inside a
   surface-mount pad wicks solder off the joint and has to be filled
   and capped, which is a different and more expensive process. Put the
   via beside the pad with a short stub. The router (`route_plan`,
   `pcb_autoroute`) puts a via in a pad only in a BGA's balls and an
   IC's exposed pad, where it is intentional and the fabricator is told
   about it.

3. **One of these DRC can enforce and one it cannot.** Altium has a
   Vias Under SMD rule, and switching it on is worth more than care
   while placing, because it checks the whole board every time.
   `pcb_create_design_rule(rule_type="vias_under_smd", allowed=False)`
   creates it. For right angles there is no rule at all: the nearest
   check fires below 90 degrees, so a board full of right-angle corners
   passes DRC silently. Look at it, or read back what you placed.
"""

#: Topic -> its text, in the order the work is done.
_TOPICS = {
    "plan": _PLAN,
    "library": _LIBRARY,
    "schematic": _SCHEMATIC,
    "board": _BOARD,
}
TOPICS = tuple(_TOPICS)

#: The whole document. It is adapted to the backend in one piece, then the
#: part asked for is cut out at its heading.
_DISCIPLINE = "\n".join([_CORE, *_TOPICS.values()])


#: What draws a plan, per backend. The discipline text was written for
#: Altium and says so in its opening paragraph; on another backend that
#: sentence names the wrong editor AND the wrong tool, which is the
#: first thing a planner reads.
_EXECUTOR = {
    "altium": ("Altium Designer", "sch_draw_template"),
    "easyeda": ("EasyEDA Pro",
                "easyeda_emit_template then easyeda_emit_template_connections"),
    "kicad": ("KiCad", "kicad_generate_schematic"),
}

#: The drawing steps and their notes run from here to the board topic. They name Altium's template tools, so another
#: backend gets its own steps in their place.
_DRAW_ANCHOR = "1. **Draw each block from a hand template.**"
_BOARD_ANCHOR = "# Topic: board"

_DRAW_BLOCK = {
    "easyeda": """1. **Draw each block from a hand template.** Plan the block the way an
   engineer draws it, every coordinate on the 100 mil grid: the IC in the
   middle, rails as straight wires with their capacitors hanging
   straight down to ground, a divider whose midpoint runs straight across
   to its pin, net labels only where a signal leaves the block. Write it
   as a template: parts by designator and position, wires through pin
   anchors by NUMBER (`U1.3`), power ports and labels.

2. **`easyeda_emit_template(template, plan_json, resolved_parts)`**
    returns the calls that place the parts there; resolve every part to
    its library pair first, then run them with
    `easyeda_run_plan(calls, confirm=true)`.

3. **Read the pins back** with `easyeda_get_schematic_pins` and convert
    to mils (its units times 10), then
    **`easyeda_emit_template_connections(template, pin_positions,
    plan_json)`** checks the wiring against the placed pins and the
    plan's nets. Fix every error and warning, then run its calls.

4. **`run_erc`**, and iterate on the plan or the template. Cap at 3
    rounds; escalate with the latest report rather than thrashing.

## Notes

- Nothing is added for you: decoupling caps, pull-ups, terminations and
  ESD diodes appear only if they are in the plan and the template.
- Cross-sheet nets get a net label (or the same flag) on each sheet
  where a participating pin lives.

""",
    "kicad": """1. **`kicad_generate_schematic(plan_json, output_path)`** writes the
   plan as a sheet: every part placed on a grid and every net carried by
   global labels. KiCad has no hand-template drawing here yet, so tidy the
   blocks in Eeschema by the rules above (rails straight, capacitors
   hanging to ground, wires within a block, labels between blocks).

2. **`run_erc`**, and iterate on the plan. Cap at 3 rounds; escalate
    with the latest report rather than thrashing.

## Notes

- Nothing is added for you: decoupling caps, pull-ups, terminations and
  ESD diodes appear only if they are in the plan.

""",
}

#: The first line of the schematic-to-PCB block, used as an anchor. The
#: block runs from here to the section on moving parts.
_ECO_ANCHOR = "1. **The ECO (schematic → PCB) is a dialog, and you drive it.**"
_AFTER_ECO_ANCHOR = "## Moving parts"

#: These two steps explain Altium's Engineering Change Order: a dialog a
#: human must click, and the trick for populating a board without it.
#: Every sentence is about a mechanism only Altium has, so swapping the
#: tool names produces the worst possible result: an EasyEDA tool name
#: wrapped in Altium mechanics, which reads as authoritative and
#: describes nothing that exists. The block is replaced wholesale
#: instead.
#:
#: What replaces it says only what has been measured. Whether these
#: editors raise a dialog for the transfer has NOT been checked on a
#: live session, so the text says to treat it as attended rather than
#: guessing either way; claiming it is headless would be inventing a
#: capability, and claiming it is modal would be inventing a
#: limitation.
_SCH_TO_PCB_BLOCK = {
    "easyeda": """1. **Schematic to PCB transfer is `easyeda_import_schematic_changes`.**
   Whether the editor raises a dialog for it has not been verified on a
   live session, so treat the call as attended: do not put it in an
   unattended run until someone has watched it once and recorded what
   happened.

2. **Placing a footprint is not the same as connecting it.**
   `easyeda_place_pcb_components` puts geometry on the board. Do not
   assume a placed part is a connected one: confirm with
   `easyeda_compare_schematic_pcb`, and read the remaining opens with
   `easyeda_get_unconnected_pins` before treating the transfer as done.
""",
    "kicad": """1. **Schematic to PCB transfer is `kicad_generate_pcb`.**
   Whether it prompts has not been verified here, so treat the call as
   attended until it has been.

2. **Placing a footprint is not the same as connecting it.** Confirm
   the board matches the schematic with `kicad_compare_sch_pcb`, and
   read the remaining opens with `kicad_get_unconnected_pins`, rather
   than assuming a placed part is a connected one.
""",
}


def _part(text: str, topic: str) -> str:
    """The core (topic '') or one topic of the adapted document. What an
    adaptation adds at the very end belongs to every part."""
    starts = [text.find(f"# Topic: {name}\n") for name in TOPICS]
    if min(starts) < 0:
        return text
    notes = text.find("\n\n> Note: ", starts[-1])
    tail = text[notes:] if notes >= 0 else ""
    bounds = [0, *starts, notes if notes >= 0 else len(text)]
    n = TOPICS.index(topic) + 1 if topic else 0
    return text[bounds[n]:bounds[n + 1]].rstrip() + "\n" + tail


def get_discipline(include_schema: bool = True, topic: str = "all") -> str:
    """The discipline doc, and the DesignPlan JSON schema unless
    ``include_schema`` is False (design_get_discipline sends it apart).

    ``topic`` picks the part: '' the core, one of ``TOPICS``, or 'all'.

    The opening paragraph is rewritten for the active backend. Only
    that paragraph: the rest of the text names Altium tools inside
    sentences that sometimes EXPLAIN why a tool is Altium-only, and
    substituting there would produce prose contradicting itself. That
    wider split is task #58; this fixes the sentence a planner reads
    first, which otherwise tells an EasyEDA user their plan is going
    into Altium.
    """
    from ..core.backends import active_backend_name

    schema_obj = DesignPlan.model_json_schema()
    schema_blob = json.dumps(schema_obj, indent=2)

    backend = active_backend_name()
    editor, executor = _EXECUTOR.get(backend, _EXECUTOR["altium"])
    text = _DISCIPLINE
    if backend != "altium":
        # Substitute the tool names too, not just the framing. This is
        # safe HERE and was checked rather than assumed: the document
        # contains no sentence explaining that a tool is unavailable
        # ("not offered", "Altium-only", "does not exist" and four more
        # phrasings all return nothing), so every reference is a plain
        # "use X to do Y" instruction where the equivalent reads
        # correctly. The same substitution over autonomy.py's prose,
        # which DOES explain unavailability, would produce text
        # contradicting itself; that is still task #58.
        #
        # Only backticked names are touched, and only where the
        # replacement is a tool this backend registers.
        from .autonomy import _EQUIVALENTS, _registered_tools

        # Two spellings, because the document uses both and only one
        # was being caught. A name written with its call signature,
        # `lib_create_standard_footprint(name, family, ...)`, is inside
        # a backtick span but is not followed by one, so matching on
        # the closing backtick alone skipped every worked example: the
        # one-call generators for a new part all survived untouched
        # while the prose around them was adapted. Matching the opening
        # parenthesis as well reaches them. Both forms keep a delimiter
        # after the name, which is what stops a shorter key rewriting
        # the front of a longer name.
        #
        # Naming the shorter-name hazard with an INVENTED example here
        # broke a guard that scans this file for tool-shaped names and
        # correctly reported it as a reference to a tool that does not
        # exist. A comment in this file is part of the surface that
        # guard reads, so examples in it have to be real.
        available = _registered_tools(backend)
        for altium_tool, swap in _EQUIVALENTS.items():
            if swap in available:
                text = text.replace(f"`{altium_tool}`", f"`{swap}`")
                text = text.replace(f"`{altium_tool}(", f"`{swap}(")

        # The transfer steps are replaced wholesale rather than translated.
        # Slicing between two anchors that contain no tool names means
        # the substitution above cannot have moved them, whichever
        # order these two steps run in.
        block = _SCH_TO_PCB_BLOCK.get(backend)
        start = text.find(_ECO_ANCHOR)
        end = text.find(_AFTER_ECO_ANCHOR)
        if block and 0 <= start < end:
            text = text[:start] + block + "\n" + text[end:]
        elif block:
            # The anchors moved. Saying so beats shipping the Altium ECO
            # rules to a backend that has no ECO, which is what a silent
            # miss would do.
            text += (
                "\n\n> Note: the transfer steps describe Altium's Engineering "
                "Change Order, which this backend does not have, and they "
                "could not be replaced automatically. Ignore them here.\n")

        block = _DRAW_BLOCK.get(backend)
        start = text.find(_DRAW_ANCHOR)
        end = text.find(_BOARD_ANCHOR)
        if block and 0 <= start < end:
            text = text[:start] + block + text[end:]
        elif block:
            text += (
                f"\n\n> Note: the drawing steps name Altium's tools and could "
                f"not be replaced automatically. On {editor} a plan is drawn "
                f"with {executor}.\n")

        target = "draw in Altium Designer from a hand\ntemplate"
        how = " from a hand\ntemplate" if backend in _DRAW_BLOCK and \
            "template" in _DRAW_BLOCK[backend].split("\n", 1)[0] else ""
        replaced = text.replace(
            target, f"draw in {editor} (via {executor}){how}", 1)
        if replaced == text:
            # A silent no-op is the failure mode here: the planner
            # would read the Altium framing believing it was corrected.
            # Say so in the text rather than pretending.
            replaced = text + (
                f"\n\n> Note: this document was written for Altium and "
                f"its opening could not be adapted. The active backend "
                f"is {editor}; a plan is run there with {executor}.\n")
        text = replaced

    if topic != "all":
        text = _part(text, topic)

    if not include_schema:
        return text
    return (
        text
        + "\n## DesignPlan JSON schema\n\nYour DesignPlan must validate "
        + "against this schema:\n\n```json\n"
        + schema_blob
        + "\n```\n"
    )
