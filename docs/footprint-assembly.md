# Footprint orientation for Altium libraries

Opt in when a library uses IC pin 1 at the lower left and two-terminal
diode cathode on the left. Both refer to the top view at library zero.
This convention belongs to the library. Individual assemblers can still
use different package origins and angles. Apply those corrections in an
[assembler placement profile](assembly-cpl.md) after export. Recheck
existing profiles when the library zero changes to avoid turning twice.

## Enable the policy

The Altium tools `lib_create_footprint_from_package`,
`lib_create_standard_footprint`, `lib_kicad_import` and
`lib_easyeda_import` take an optional `assembly` object. Imports apply
it to the Altium plan only. Omit the argument for the server default.
Set `EDA_AGENT_FOOTPRINT_POLICY=lower_left` in the MCP server environment
and restart it to opt in across calls. Unset or `off` preserves the
drawing orientation. An explicit object overrides that default.

| Example value for `assembly` | Effect |
| --- | --- |
| `{"policy":"off"}` | Use the original generator or import plan. |
| `{}` | Enable the policy with automatic family selection. |
| `{"role":"ic"}` | Turn a confirmed IC, including one in a SOT package. |
| `{"role":"diode","pins":{"1":"K","2":"A"}}` | Check the supplied symbol mapping and put pad 1 on the left. |

Use the diode example only after checking the actual symbol and
datasheet. The tools never renumber pins or pads. The optional `pins`
map uses symbol designators as keys and pin names as values. Its keys
must match all numbered lands, including a numbered thermal pad.
For ICs this checks designators only. For diodes the accepted names are
K or Cathode and A or Anode, case insensitive. An imported symbol is
checked independently. Passing a second map cannot override a conflict.
Generators cannot inspect a symbol that has not been supplied.

## Automatic selection and review

- SOIC, SON, QFP, QFN, standard quad and even standard dual packages
  with at least eight pads use the IC rule. The turn is a multiple of
  90 degrees about the origin. A footprint already in the target
  quadrant stays there. A centre-line pin 1 needs manual review.
- SOD and imported two-pin symbols with clear anode and cathode names
  use the diode rule. A generated SOD needs a verified pin map.
  Use `polarized=true` on a generic chip package for a polarity dot.
- Other families, including SOT, BGA and connectors, and imports
  without an identified role keep their orientation and get a review
  note. Supply an explicit role only when the drawing justifies it.
- Read `assembly.rotation_ccw` and `assembly.review` in the creation
  reply or the import plan's `summary.assembly`. Review notes remain
  open even if the operation succeeded.

## What to verify

1. Give the package in the datasheet frame. Drawing checks run before
   orientation. The package tool rotates lands, paste windows, silk,
   assembly art, courtyard and body together. The reference stays
   upright. STEP generation uses the original drawing and applies the
   turn once at link time. Check the resulting 3D view, especially
   when replacing a model later. A failed STEP rotation can leave an
   incomplete footprint in the open library.
2. The package tool checks positive manual mask and paste openings
   and checks rectangular thermal paste windows for overlap and
   containment in the pad bounding box. Use this tool for exposed
   pads. Check rule-driven openings, corner clearances, mask webs,
   paste coverage and via treatment in the final board and CAM.
3. For an import, inspect the plan before execution. A required turn
   uses `lib_rotate_footprint` with `save=false` after art and resolved
   models, before symbol linking. Stop on errors, mismatches or
   unturned objects. Inspect the actual polarity mark, model and
   apertures before saving. Import planning cannot verify final CAM.
4. Check symbol functions against the datasheet and verify pin 1 or
   cathode against nets on both board sides in the assembler preview.
   Recheck after each upload.

The policy covers new footprints made by the four tools above.
Low-level primitive edits, copies, existing parts and placed boards
are outside its scope.
